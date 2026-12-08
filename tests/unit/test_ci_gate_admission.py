"""CI's two admission jobs, the release guard and the nightly dashboard soak.

``gate-admission`` is the required check: on every pull request it waits for the
``local-gate`` commit status the local gate posted for the head, and every other
required context is a certificate that needs it, so no required check turns
green on a head nobody gated. ``ci-admission`` is what the lanes need: it admits
a draft from this repository at once, so the lanes run beside the local gate,
and waits for the status on any other pull request
(``docs/superpowers/specs/2026-12-06-draft-pr-hostless-ci-design.md``).
"""

import json

import pytest
import yaml

from scripts import local_gate_status
from scripts.import_budget_delta import INSTRUMENT_PATHS
from tests._fixtures.gha_matrix import expand_names as _expand
from tests._fixtures.gha_matrix import matrix_rows, render
from tests._fixtures.paths import CHECKOUT_ROOT
from tests.unit.test_coverage_floors import makefile_variable
from tests.unit.test_lane_invariants import _PRIMARY_CI_SESSIONS

pytestmark = pytest.mark.interpreter_agnostic

_WORKFLOWS = CHECKOUT_ROOT / ".github" / "workflows"
CI = yaml.safe_load((_WORKFLOWS / "ci.yml").read_text())
RELEASE = yaml.safe_load((_WORKFLOWS / "release.yml").read_text())
NIGHTLY = yaml.safe_load((_WORKFLOWS / "nightly.yml").read_text())
_MAKEFILE = (CHECKOUT_ROOT / "Makefile").read_text()
ACTION = yaml.safe_load((CHECKOUT_ROOT / ".github/actions/hostless-setup/action.yml").read_text())


def _required() -> list[str]:
    return json.loads((CHECKOUT_ROOT / ".github/required_contexts.json").read_text())


AWAITS = "env.AWAIT_LOCAL_GATE == 'true'"
SKIPS = "env.AWAIT_LOCAL_GATE != 'true'"
GATE = local_gate_status.ADMISSION_JOB
LANES_GATE = local_gate_status.CI_ADMISSION_JOB
ADMISSIONS = {GATE, LANES_GATE}
PR_NOT_DEPENDABOT = (
    "github.event_name == 'pull_request'"
    f" && github.event.pull_request.user.login != '{local_gate_status.DEPENDABOT}'"
)
DRAFT_HERE = (
    "github.event.pull_request.draft"
    " && github.event.pull_request.head.repo.full_name == github.repository"
)
"""A draft pull request from a branch of this repository: a fork's draft gets no ungated run."""
CERTIFICATES_OF_THE_GATE = {
    "hostless-primary",
    "hostless-canary",
    "hostless-interior",
    "import-budget",
    "lane-certificate",
}
"""Every job that needs ``gate-admission``, besides the failure report."""


UNMET_NOTE = {
    "name": "Name the unmet gate-admission",
    "if": "needs.gate-admission.result != 'success'",
    "run": 'echo "::error title=gate-admission ${{ needs.gate-admission.result }}::$GATE_UNMET"',
}
"""A certificate's first step: on a draft its red waits only for the gate, and says so."""


def _verdict(job: dict) -> dict:
    """The step that decides *job*, a certificate, after the note naming an unmet admission.

    The note only echoes, and the verdict keeps the default ``success()``: the note cannot
    turn a certificate green, and a failed note would only skip the verdict, which fails.
    """
    note, verdict = job["steps"]
    assert note == UNMET_NOTE
    assert "if" not in verdict
    return verdict


def _needs(job: dict) -> "list[str]":
    needs = job.get("needs", [])
    return [needs] if isinstance(needs, str) else needs


@pytest.mark.parametrize("job_id", sorted(ADMISSIONS))
def test_an_admission_runs_on_every_event_and_polls_only_when_it_awaits_the_status(job_id):
    job = CI["jobs"][job_id]
    assert "if" not in job
    assert "needs" not in job
    assert job["permissions"] == {"statuses": "read", "contents": "read"}
    assert job["env"]["GH_TOKEN"] == "${{ github.token }}"
    polling = [s for s in job["steps"] if "local_gate_status.py await" in s.get("run", "")]
    assert len(polling) == 1
    assert polling[0]["if"] == AWAITS
    assert '--sha "${{ github.event.pull_request.head.sha }}"' in polling[0]["run"]
    assert '--repo-slug "$GITHUB_REPOSITORY"' in polling[0]["run"]
    checkout = next(s for s in job["steps"] if s.get("uses", "").startswith("actions/checkout"))
    assert checkout["with"] == {
        "ref": "${{ github.event.pull_request.head.sha }}",
        "fetch-depth": 0,
    }
    noop = [s for s in job["steps"] if s.get("if") == SKIPS]
    assert len(noop) == 1
    conditions = [s["if"] for s in job["steps"]]
    assert conditions == [SKIPS] + [AWAITS] * (len(conditions) - 1)


def test_gate_admission_awaits_the_status_on_every_pull_request_dependabot_did_not_author():
    """Draft or not: what the required check accepts never depends on draft-ness.

    A Dependabot head is admitted without the wait so CI judges the bump; the
    ruleset's own ``local-gate`` requirement still stops it merging ungated. The
    test reads the pull request's author: ``github.actor`` names whoever
    triggered the event.
    """
    decision = CI["jobs"][GATE]["env"]["AWAIT_LOCAL_GATE"]
    assert decision == f"${{{{ {PR_NOT_DEPENDABOT} }}}}"
    assert "draft" not in decision
    assert "github.actor" not in decision
    assert "local-gate" in _required()
    assert GATE in _required()
    assert LANES_GATE not in _required()


def test_ci_admission_lets_a_draft_from_this_repository_through_and_awaits_every_other_pr():
    decision = CI["jobs"][LANES_GATE]["env"]["AWAIT_LOCAL_GATE"]
    assert decision == f"${{{{ {PR_NOT_DEPENDABOT} && !({DRAFT_HERE}) }}}}"
    assert CI["jobs"][LANES_GATE]["timeout-minutes"] == 8


def test_both_admissions_wait_the_same_default_poll_within_their_limit():
    """A draft's gate queues for the one bed behind other branches' gates, so a longer
    draft wait would rarely see it land and would hold a runner idle meanwhile; ``make
    gate-status`` re-runs gate-admission once the gate is green instead.

    The script's default wait (polls x interval) fits inside the job's limit with room for
    checkout and setup, so a gate that is not there yet fails with the remedy, not a cancel.
    """
    wait = local_gate_status._parser().parse_args(
        ["await", "--repo-slug", "o/r", "--sha", "s", "--base", "b"]
    )
    runs = []
    for job_id in sorted(ADMISSIONS):
        job = CI["jobs"][job_id]
        assert set(job["env"]) == {"GH_TOKEN", "AWAIT_LOCAL_GATE"}, job_id
        assert wait.attempts * wait.interval / 60 + 2 <= job["timeout-minutes"], job_id
        (polling,) = [s for s in job["steps"] if "local_gate_status.py await" in s.get("run", "")]
        assert "--attempts" not in polling["run"], job_id
        assert "--interval" not in polling["run"], job_id
        runs.append(polling["run"])
    assert runs[0] == runs[1]


def test_every_lane_needs_ci_admission_and_only_the_certificates_need_gate_admission():
    """Re-running gate-admission re-runs its dependents: certificates only, never a lane."""
    for job_id, job in CI["jobs"].items():
        if job_id in ADMISSIONS:
            continue
        assert LANES_GATE in _needs(job), job_id
    needing_gate = {job_id for job_id, job in CI["jobs"].items() if GATE in _needs(job)}
    assert needing_gate == CERTIFICATES_OF_THE_GATE | {"report-failure"}


@pytest.mark.parametrize("job_id", sorted(CERTIFICATES_OF_THE_GATE))
def test_a_certificate_always_runs_and_fails_unless_both_admissions_succeeded(job_id):
    job = CI["jobs"][job_id]
    assert job["if"] == "always()"
    assert _needs(job)[:2] == [GATE, LANES_GATE]
    step = _verdict(job)
    run = step["run"]
    if job_id == "lane-certificate":
        assert step["env"]["NEEDS"] == "${{ toJSON(needs) }}"
        assert '.["gate-admission"].result == "success"' in run
        assert '.["ci-admission"].result == "success"' in run
    else:
        assert run.startswith(
            'test "${{ needs.gate-admission.result }}" = success'
            ' && test "${{ needs.ci-admission.result }}" = success && '
        )


def test_the_unmet_gate_note_tells_a_reader_what_the_red_waits_for():
    """A workflow command ends at a newline, so the note must be one line."""
    note = CI["env"]["GATE_UNMET"]
    assert note == " ".join(note.split())
    assert "make gate-tip" in note
    assert "make gate-status" in note
    assert "never a lane" in note


def test_every_required_context_a_ci_job_produces_comes_from_a_certificate_of_the_gate():
    """A lane's own check is never required: on a draft it passes before the local gate."""
    required = set(_required()) - {"local-gate", local_gate_status.OWNER_APPROVAL, GATE}
    for job_id, job in CI["jobs"].items():
        produced = set(_expand(job_id, job)) & required
        if produced:
            assert job_id in CERTIFICATES_OF_THE_GATE, (job_id, produced)


def test_the_lane_certificate_names_each_lane_s_required_contexts_and_the_lanes_do_not():
    cert = CI["jobs"]["lane-certificate"]
    rows = matrix_rows(cert)
    lanes = {row["lane"] for row in rows}
    assert set(_needs(cert)) == ADMISSIONS | lanes
    assert cert["strategy"]["fail-fast"] is False
    assert cert["permissions"] == {}
    assert cert["timeout-minutes"] == 5
    for row in rows:
        assert row["context"] in _required(), row
        lane = CI["jobs"][row["lane"]]
        assert row["context"] not in _expand(row["lane"], lane), row
    by_lane: "dict[str, list[str]]" = {}
    for row in rows:
        by_lane.setdefault(row["lane"], []).append(row["context"])
    # each lane's rows are its own names, less the -lane infix
    for lane_id, contexts in by_lane.items():
        names = [n.replace("-lane", "", 1) for n in _expand(lane_id, CI["jobs"][lane_id])]
        assert sorted(names) == sorted(contexts), lane_id
    step = _verdict(cert)
    assert step["env"]["LANE"] == "${{ matrix.lane }}"
    assert step["run"] == (
        'jq -e --arg lane "$LANE" '
        '\'.["gate-admission"].result == "success" and .["ci-admission"].result == "success"'
        ' and .[$lane].result == "success"\' <<<"$NEEDS"'
    )


def test_the_lane_certificate_needs_exactly_its_rows_lanes_and_no_check_name_is_spelt_twice():
    """A lane dropped from ``needs:`` would read as null and fail closed, but a lane in
    ``needs:`` with no row would certify nothing; and two jobs giving one check name
    would leave the required check ambiguous."""
    cert = CI["jobs"]["lane-certificate"]
    lanes = {row["lane"] for row in matrix_rows(cert)}
    assert set(_needs(cert)) - ADMISSIONS == lanes
    names = [name for job_id, job in CI["jobs"].items() for name in _expand(job_id, job)]
    assert len(names) == len(set(names)), sorted(n for n in names if names.count(n) > 1)


MAIN_ONLY_REPORT = "failure() && github.ref == 'refs/heads/main'"


@pytest.mark.parametrize("workflow", [CI, NIGHTLY], ids=["ci", "nightly"])
def test_an_issue_is_filed_only_for_a_failed_run_on_main(workflow):
    """A pull request's checks run on ``refs/pull/<n>/merge`` and a hand-dispatched run on
    its own branch; only a red ``main`` is worth an issue, in every workflow that files one.
    """
    assert workflow["jobs"]["report-failure"]["if"] == MAIN_ONLY_REPORT


def test_report_failure_waits_for_both_admission_jobs():
    assert set(CI["jobs"]["report-failure"]["needs"]) >= ADMISSIONS


def test_every_required_context_but_the_status_and_the_approval_is_a_declared_job():
    """``owner-approval`` is a status its own workflow posts (``test_owner_approval.py``)."""
    declared = {name for job_id, job in CI["jobs"].items() for name in _expand(job_id, job)}
    required = _required()
    elsewhere = {"local-gate", local_gate_status.OWNER_APPROVAL}
    assert set(required) - elsewhere <= declared, set(required) - elsewhere - declared
    assert local_gate_status.OWNER_APPROVAL not in declared
    assert "busybox-artifacts (x86_64)" not in required
    assert "report-failure" not in required


def test_expand_follows_the_matrix_and_never_falls_back_to_the_id_of_a_named_job():
    matrix = {"python": ["3.10", "3.11"]}
    assert _expand(
        "tests", {"name": "tests_hostless-${{ matrix.python }}", "strategy": {"matrix": matrix}}
    ) == [
        "tests_hostless-3.10",
        "tests_hostless-3.11",
    ]
    assert _expand("x", {"name": "fixed"}) == ["fixed"]
    assert _expand("x", {}) == ["x"]
    interior = CI["jobs"]["tests"]["strategy"]["matrix"]["python"]
    assert _expand("tests", CI["jobs"]["tests"]) == [f"tests_hostless_unit-{v}" for v in interior]
    assert _expand("hostless-interior", CI["jobs"]["hostless-interior"]) == [
        f"tests_hostless-{v}" for v in interior
    ]
    required = _required()
    # a required context spelt as an id would never turn green
    assert "tests" not in required
    assert "hostless-interior" not in required
    assert "dashboard" not in required


def test_lint_python_checks_the_lock_before_any_sync_and_collects_before_the_api_steps():
    runs = [s.get("run", "").strip() for s in CI["jobs"]["lint-python"]["steps"]]
    lock = runs.index("make lock-check")
    collect = runs.index("make collect-check")
    api = runs.index("make check-api-teaching")
    assert runs[lock - 1] == "uv python install 3.10"
    assert not any(r.startswith("uv run") or "uv sync" in r for r in runs[:lock])
    assert lock < runs.index("uv run nox -s lint") < collect < api
    assert not any("make web" in r for r in runs)


def test_the_status_and_the_job_have_different_names():
    job_name = CI["jobs"][local_gate_status.ADMISSION_JOB]["name"]
    assert job_name == local_gate_status.ADMISSION_JOB
    assert job_name != local_gate_status.CONTEXT


def test_the_release_guard_checks_the_tag_is_on_main_and_never_reads_ci():
    """#1554: the guard publishes a tag on main without waiting for main's CI on it."""
    guard = RELEASE["jobs"]["guard"]
    assert guard["permissions"] == {"contents": "read"}
    assert "env" not in guard
    checkout = next(s for s in guard["steps"] if s.get("uses", "").startswith("actions/checkout"))
    assert checkout["with"] == {"fetch-depth": 0}
    verify = [s for s in guard["steps"] if "merge-base --is-ancestor" in s.get("run", "")]
    assert len(verify) == 1
    runs = "\n".join(s.get("run", "") for s in guard["steps"])
    assert "ci-verdict" not in runs
    assert "gh " not in runs
    assert not any("|| true" in s.get("run", "") for s in guard["steps"])


def test_a_dependabot_head_gets_local_gate_from_a_workflow_that_never_runs_its_code():
    """#1555: once CI passes on a Dependabot pull request, a workflow_run workflow posts
    local-gate through stamp-dependabot. It checks out main (no ref), never the head."""
    stamp = yaml.safe_load((_WORKFLOWS / "dependabot-local-gate.yml").read_text())
    # PyYAML reads the bare `on:` key as True
    assert stamp[True] == {"workflow_run": {"workflows": [CI["name"]], "types": ["completed"]}}
    [job] = stamp["jobs"].values()
    for clause in (
        f"github.event.workflow_run.path == '.github/workflows/{local_gate_status.WORKFLOW}'",
        "github.event.workflow_run.event == 'pull_request'",
        "github.event.workflow_run.conclusion == 'success'",
        "startsWith(github.event.workflow_run.head_branch, 'dependabot/')",
    ):
        assert clause in job["if"]
    assert job["permissions"] == {
        "contents": "read",
        "pull-requests": "read",
        "statuses": "write",
    }
    checkout = next(s for s in job["steps"] if s.get("uses", "").startswith("actions/checkout"))
    # main's scripts, never the pull request's, and no credentials left behind
    assert checkout["with"] == {"persist-credentials": False}
    [run] = [s["run"] for s in job["steps"] if "run" in s]
    assert run.startswith("python3 scripts/local_gate_status.py stamp-dependabot ")
    assert '--sha "${{ github.event.workflow_run.head_sha }}"' in run
    assert "|| true" not in run


def test_nightly_has_a_dashboard_soak_job_the_failure_report_watches():
    job = NIGHTLY["jobs"]["dashboard-soak"]
    assert any(s.get("run") == "make dashboard-soak" for s in job["steps"])
    assert "dashboard-soak" in NIGHTLY["jobs"]["report-failure"]["needs"]


def test_include_entries_merge_into_matching_rows_and_append_only_when_none_match():
    job = {
        "strategy": {
            "matrix": {
                "python": ["3.10", "3.11"],
                "include": [{"python": "3.10", "sessions": "a b"}, {"os": "mac", "python": "3.12"}],
            }
        }
    }
    assert matrix_rows(job) == [
        {"python": "3.10", "sessions": "a b"},
        {"python": "3.11"},
        {"os": "mac", "python": "3.12"},
    ]
    everywhere = {"strategy": {"matrix": {"py": ["3.10", "3.11"], "include": [{"os": "x"}]}}}
    assert matrix_rows(everywhere) == [{"py": "3.10", "os": "x"}, {"py": "3.11", "os": "x"}]


def test_nightly_unit_matrix_renders_six_rows_each_naming_its_sessions():
    job = NIGHTLY["jobs"]["unit-matrix"]
    rows = matrix_rows(job)
    assert len(rows) == 6
    runs = [str(s["run"]) for s in job["steps"] if "run" in s]
    for row in rows:
        assert "sessions" in row, row
        for run in runs:
            assert "${{ matrix.sessions }}" not in render(run, row)


def test_expand_renders_include_entries_and_unnamed_matrix_values_as_github_does():
    included = {
        "name": "run ${{ matrix.browser }}",
        "strategy": {"matrix": {"include": [{"browser": "chromium"}, {"browser": "firefox"}]}},
    }
    assert _expand("j", included) == ["run chromium", "run firefox"]
    plain = {"name": "soak", "strategy": {"matrix": {"py": ["3.10", "3.12"], "os": ["a"]}}}
    assert _expand("j", plain) == ["soak (3.10, a)", "soak (3.12, a)"]
    assert _expand("job_id", {"strategy": {"matrix": {"py": ["3.10"]}}}) == ["job_id (3.10)"]
    assert _expand("j", {"name": "solo"}) == ["solo"]


LEG_JOBS = [
    "tests-primary",
    "tests-canary",
    "tests",
    "repeat-primary",
    "repeat-canary",
    "repeat-interior",
]
# certificate -> (its contexts, the needs that must succeed, the needs that may be skipped:
# the repeat, and on the primary the host-record lane)
CERTIFICATES = {
    "hostless-primary": (
        ["tests_hostless-3.10"],
        ["gate-admission", "ci-admission", "tests-primary", "coverage-hostless", "budget-scope"],
        ["repeat-primary", "host-record"],
    ),
    "hostless-canary": (
        ["tests_hostless-3.15"],
        ["gate-admission", "ci-admission", "tests-canary"],
        ["repeat-canary"],
    ),
    "hostless-interior": (
        [
            "tests_hostless-3.11",
            "tests_hostless-3.12",
            "tests_hostless-3.13",
            "tests_hostless-3.14",
        ],
        ["gate-admission", "ci-admission", "tests"],
        ["repeat-interior"],
    ),
}


@pytest.mark.parametrize("job_id", sorted(CERTIFICATES))
def test_a_hostless_certificate_keeps_its_names_and_accepts_success_or_a_skipped_repeat(job_id):
    """A skipped required check counts as passing, so the certificate must run
    (``always()``) and turn red on any need that is not ``success``.

    The repeat may be ``skipped``: its own ``if:`` skips it on a push to
    ``main``, and the only other way it is skipped is a refused admission, which
    the first clause fails. So may the host-record lane, which its own ``if:``
    skips when the diff does not reach the record (``budget-scope``'s answer).
    """
    names, needs, skippable = CERTIFICATES[job_id]
    job = CI["jobs"][job_id]
    assert _expand(job_id, job) == names
    assert job["needs"] == [*needs, *skippable]
    assert job["if"] == "always()"
    assert CI["jobs"][skippable[0]]["if"] == "github.event_name == 'pull_request'"
    for name in skippable[1:]:
        assert CI["jobs"][name]["if"] == "needs.budget-scope.outputs.host_record == 'true'"
    step = _verdict(job)
    clauses = []
    for name in skippable:
        result = f'"${{{{ needs.{name}.result }}}}"'
        if name == "host-record":
            # skipped is accepted only when the path decision ran and said "not reached"
            answer = '"${{ needs.budget-scope.outputs.host_record }}"'
            clauses.append(
                f"{{ test {result} = success"
                f" || {{ test {result} = skipped && test {answer} = false; }}; }}"
            )
        else:
            clauses.append(f"{{ test {result} = success || test {result} = skipped; }}")
    assert step["run"] == " && ".join(
        [*(f'test "${{{{ needs.{n}.result }}}}" = success' for n in needs), *clauses]
    )
    assert set(names) <= set(_required())


def test_the_interior_pythons_are_one_list_for_the_lane_its_repeat_and_its_certificate():
    """A ``needs:`` names a whole matrix job, never one row, so each of the three jobs
    carries the list: they must carry the same one, or a Python's lane or repeat would
    run with no context certifying it."""
    lists = [
        CI["jobs"][job_id]["strategy"]["matrix"]["python"]
        for job_id in ("tests", "repeat-interior", "hostless-interior")
    ]
    assert all(each == lists[0] for each in lists), lists


def _fold_sessions() -> "list[str]":
    """The primary's hostless sessions, from their one home: the Makefile's fold list."""
    return makefile_variable(_MAKEFILE, "HOSTLESS_FOLD_SESSIONS").split()


def test_every_list_of_the_primarys_sessions_is_the_fold_list():
    """CI's primary matrix, nightly's 3.10 row and the partition pin's list are the sessions
    the fold combines: a session uploaded but not folded would leave the floor judged on part
    of the primary's selection."""
    fold = set(_fold_sessions())
    assert fold, "the fold names no session"
    assert set(CI["jobs"]["tests-primary"]["strategy"]["matrix"]["session"]) == fold
    (row,) = [
        r for r in matrix_rows(NIGHTLY["jobs"]["unit-matrix"]) if r["python-version"] == "3.10"
    ]
    assert {s.removesuffix("-3.10") for s in row["sessions"].split()} == fold
    assert set(_PRIMARY_CI_SESSIONS) == fold


def test_the_primary_legs_check_the_data_file_then_upload_it_and_the_fold_downloads_it():
    primary = CI["jobs"]["tests-primary"]
    sessions = primary["strategy"]["matrix"]["session"]
    assert sessions == _fold_sessions()
    assert _expand("tests-primary", primary) == [f"{s}-3.10" for s in sessions]
    steps = primary["steps"]
    runs = [s.get("run", "") for s in steps]
    assert "uv run nox -s ${{ matrix.session }}-3.10" in runs
    check = runs.index("test -f reports/coverage/.coverage")
    assert steps[check]["name"] == "the session's combined data exists"
    upload = next(i for i, s in enumerate(steps) if s.get("uses") == "actions/upload-artifact@v7")
    assert check < upload
    assert steps[upload]["with"] == {
        "name": "coverage-${{ matrix.session }}-3.10",
        "path": "reports/coverage/.coverage*",
        "include-hidden-files": True,
        "if-no-files-found": "error",
    }
    canary = CI["jobs"]["tests-canary"]
    assert _expand("tests-canary", canary) == [
        "tests_hostless_unit-3.15",
        "tests_hostless_e2e-3.15",
    ]
    assert not any("upload-artifact" in s.get("uses", "") for s in canary["steps"])
    fold = CI["jobs"]["coverage-hostless"]
    assert fold["needs"] == ["ci-admission", "tests-primary"]
    download = next(s for s in fold["steps"] if s.get("uses") == "actions/download-artifact@v8")
    assert download["with"] == {"pattern": "coverage-*", "path": "reports/coverage/hostless"}
    fold_runs = [s.get("run", "") for s in fold["steps"]]
    assert "uv python install 3.10" in fold_runs
    assert fold_runs[-1] == "make coverage-hostless-fold"


def test_the_leg_jobs_share_one_setup_action():
    for job_id in LEG_JOBS:
        steps = CI["jobs"][job_id]["steps"]
        assert steps[0]["uses"].startswith("actions/checkout"), job_id
        assert steps[1]["uses"] == "./.github/actions/hostless-setup", job_id
        assert "python" in steps[1]["with"], job_id
    assert ACTION["runs"]["using"] == "composite"
    assert ACTION["inputs"]["python"]["required"] is True
    run_steps = [s for s in ACTION["runs"]["steps"] if "run" in s]
    assert run_steps
    assert all(s.get("shell") == "bash" for s in run_steps)
    assert "uv python install ${{ inputs.python }}" in [s["run"] for s in run_steps]


def test_report_failure_needs_every_job():
    others = set(CI["jobs"]) - {"report-failure"}
    assert set(CI["jobs"]["report-failure"]["needs"]) == others


def test_expand_renders_a_session_matrix():
    job = {"name": "${{ matrix.session }}-3.15", "strategy": {"matrix": {"session": ["a", "b"]}}}
    assert _expand("j", job) == ["a-3.15", "b-3.15"]


# --- the import-budget gate -------------------------------------------------


def _step_runs(job: dict) -> "list[str]":
    return [s["run"] for s in job["steps"] if "run" in s]


def test_the_budget_scope_job_asks_gate_scope_and_the_delta_s_base_tag_verb_and_names_no_path():
    job = CI["jobs"]["budget-scope"]
    assert job["needs"] == ["ci-admission"]
    assert "if" not in job, "the certificate needs its answer on every event"
    assert set(job["outputs"]) == {"run", "host_record", "tag", "base", "head"}
    checkout = next(s for s in job["steps"] if s.get("uses", "").startswith("actions/checkout"))
    assert checkout["with"]["fetch-depth"] == 0
    assert checkout["with"]["fetch-tags"] is True
    runs = "\n".join(_step_runs(job))
    # gate_scope imports gate_stamp_common, which imports tomli on 3.10, and
    # the delta's base-tag verb reads cliff.toml's release tags through
    # release_events, which imports it too.
    assert "uv run --no-project --with tomli python scripts/gate_scope.py --budget-eligible" in runs
    assert "python scripts/gate_scope.py --host-record-eligible" in runs
    assert "uv run --no-project --with tomli python scripts/import_budget_delta.py base-tag" in runs
    assert "git merge-base" in runs
    assert "0000000000000000000000000000000000000000" in runs
    assert "src/" not in runs, "which paths matter is gate_scope's decision, not the workflow's"
    assert "pyproject" not in runs


def test_the_budget_legs_run_only_when_the_scope_job_says_so_and_never_fail_fast():
    job = CI["jobs"]["import-budget-delta"]
    assert job["needs"] == ["ci-admission", "budget-scope"]
    assert job["if"] == "needs.budget-scope.outputs.run == 'true'"
    assert job["strategy"]["fail-fast"] is False
    assert job["strategy"]["matrix"]["python"] == ["3.10", "3.11", "3.12", "3.13", "3.14", "3.15"]
    assert _expand("import-budget-delta", job) == [
        f"import-budget-delta ({m})" for m in ("3.10", "3.11", "3.12", "3.13", "3.14", "3.15")
    ]
    assert job["timeout-minutes"] == 45
    steps = job["steps"]
    assert steps[0]["with"]["ref"] == "${{ needs.budget-scope.outputs.head }}"
    setup = next(s for s in steps if s.get("uses") == "./.github/actions/hostless-setup")
    assert setup["with"] == {"python": "${{ matrix.python }}"}
    image = next(s for s in steps if s.get("id") == "img")
    assert image["run"] == 'echo "v=$ImageVersion" >> "$GITHUB_OUTPUT"'
    # restore + save (always) with one key: a growth stop fails the job, and a
    # plain actions/cache saves only on success, so every re-run re-measured the base.
    key = (
        "budget-base-${{ needs.budget-scope.outputs.tag }}-${{ matrix.python }}"
        "-${{ hashFiles('scripts/import_budget.py', 'scripts/uv_env.py', 'tests/_fixtures/**') }}"
        "-${{ runner.os }}-${{ steps.img.outputs.v }}"
    )
    for instrument in INSTRUMENT_PATHS:  # a change to any instrument file invalidates the cache
        assert f"'{instrument}" in key, instrument
    path = "reports/budget/${{ needs.budget-scope.outputs.tag }}"
    caches = [s for s in steps if s.get("uses", "").startswith("actions/cache")]
    assert [s["uses"].split("@")[0] for s in caches] == [
        "actions/cache/restore",
        "actions/cache/save",
    ]
    restore, save = caches
    measure = next(s for s in steps if "import_budget_delta.py measure" in s.get("run", ""))
    assert steps.index(image) < steps.index(restore) < steps.index(measure) < steps.index(save)
    assert restore["with"] == {"path": path, "key": key}
    assert save["with"] == {"path": path, "key": key}
    assert save["if"] == "always()"
    assert measure["run"] == (
        'uv run python scripts/import_budget_delta.py measure --minors "${{ matrix.python }}"'
        ' --base-rev "${{ needs.budget-scope.outputs.base }}"'
    )
    upload = next(s for s in steps if s.get("uses", "").startswith("actions/upload-artifact"))
    assert upload["if"] == "always()"
    assert upload["with"]["name"] == "budget-${{ matrix.python }}"
    assert upload["with"]["path"] == "reports/budget/"


def test_the_budget_certificate_is_required_always_runs_and_accepts_a_skipped_leg():
    job = CI["jobs"]["import-budget"]
    assert job["needs"] == ["gate-admission", "ci-admission", "budget-scope", "import-budget-delta"]
    assert job["if"] == "always()"
    assert job["timeout-minutes"] == 5
    step = _verdict(job)
    assert step["run"] == (
        'test "${{ needs.gate-admission.result }}" = success'
        ' && test "${{ needs.ci-admission.result }}" = success'
        ' && test "${{ needs.budget-scope.result }}" = success'
        ' && { test "${{ needs.import-budget-delta.result }}" = success'
        ' || test "${{ needs.import-budget-delta.result }}" = skipped; }'
    )
    assert "import-budget" in _required()
    assert {"budget-scope", "import-budget-delta", "import-budget"} <= set(
        CI["jobs"]["report-failure"]["needs"]
    )
