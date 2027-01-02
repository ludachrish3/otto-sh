"""CI's admission job, the release guard and the nightly dashboard soak.

``gate-admission`` is CI's first job: on a pull request it waits for the
``local-gate`` commit status the local gate posted for the head (and passes at once a head whose
plan stamps no lane), and every other job ``needs:`` it, so no validation runs for a head nobody
gated. It runs the head's own code, so it decides only whether CI starts: ``local-gate`` stays a
required status, and the ``local-gate-stamp`` workflow posts it with main's code.
"""

import itertools
import json
import re
import subprocess

import pytest
import yaml

from scripts import local_gate_status
from scripts.bed.hosted import NIGHTS
from scripts.import_budget_delta import INSTRUMENT_PATHS
from tests._fixtures.gha_matrix import expand_names as _expand
from tests._fixtures.gha_matrix import matrix_rows, render
from tests._fixtures.gitrepo import TmpGitRepo, git_env
from tests._fixtures.paths import CHECKOUT_ROOT
from tests.unit.test_coverage_floors import makefile_variable
from tests.unit.test_lane_invariants import _PRIMARY_CI_SESSIONS, _UNIT_PARTS, _UNIT_SESSION

pytestmark = pytest.mark.interpreter_agnostic

_WORKFLOWS = CHECKOUT_ROOT / ".github" / "workflows"
CI = yaml.safe_load((_WORKFLOWS / "ci.yml").read_text())
RELEASE = yaml.safe_load((_WORKFLOWS / "release.yml").read_text())
NIGHTLY = yaml.safe_load((_WORKFLOWS / "nightly.yml").read_text())
_MAKEFILE = (CHECKOUT_ROOT / "Makefile").read_text()


def _required() -> list[str]:
    return json.loads((CHECKOUT_ROOT / ".github/required_contexts.json").read_text())


AWAITS = "env.AWAIT_LOCAL_GATE == 'true'"
SKIPS = "env.AWAIT_LOCAL_GATE != 'true'"


def test_gate_admission_runs_on_every_event_and_polls_only_when_it_awaits_the_status():
    job = CI["jobs"]["gate-admission"]
    assert "if" not in job
    assert set(job["permissions"].values()) == {"read"}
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


def test_each_push_to_main_has_its_own_run_and_a_pull_request_keeps_only_its_newest():
    """In one group for all of main, a landing's run would wait for the one before it, and
    GitHub would drop all but the newest of the waiting ones."""
    pull_request = "github.event_name == 'pull_request'"
    assert CI["concurrency"] == {
        "group": "ci-${{ github.workflow }}-${{ "
        + pull_request
        + " && github.ref || github.sha }}",
        "cancel-in-progress": "${{ " + pull_request + " }}",
    }


def test_only_a_pull_request_dependabot_did_not_author_awaits_the_status():
    """One expression decides whether admission waits, and every step reads it but those that
    look for the run that tested a push to main, which no pull request reaches.

    A Dependabot head is admitted without the wait so CI judges the bump; the
    ruleset's own ``local-gate`` requirement still stops it merging ungated. The
    test reads the pull request's author: ``github.actor`` names whoever
    triggered the event.
    """
    job = CI["jobs"]["gate-admission"]
    decision = job["env"]["AWAIT_LOCAL_GATE"]
    assert decision == (
        "${{ github.event_name == 'pull_request'"
        f" && github.event.pull_request.user.login != '{local_gate_status.DEPENDABOT}' }}}}"
    )
    assert "github.actor" not in decision
    [asks] = [s["if"] for s in job["steps"] if s.get("id") == "tested"]
    assert asks == "github.event_name == 'push' && github.run_attempt == 1", (
        "a run started again would skip what failed"
    )
    others = [s["if"] for s in job["steps"] if s["if"] != asks]
    assert set(others) == {SKIPS, AWAITS}
    assert "local-gate" in _required()


def test_every_validation_job_needs_the_admission_job():
    for job_id, job in CI["jobs"].items():
        if job_id == "gate-admission":
            continue
        assert "gate-admission" in job["needs"], job_id


MAIN_ONLY_REPORT = "failure() && github.ref == 'refs/heads/main'"


@pytest.mark.parametrize("workflow", [CI, NIGHTLY], ids=["ci", "nightly"])
def test_an_issue_is_filed_only_for_a_failed_run_on_main(workflow):
    """A pull request's checks run on ``refs/pull/<n>/merge`` and a hand-dispatched run on
    its own branch; only a red ``main`` is worth an issue, in every workflow that files one.
    """
    assert workflow["jobs"]["report-failure"]["if"] == MAIN_ONLY_REPORT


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
    assert guard["permissions"] == {"contents": "read", "actions": "read"}
    assert "env" not in guard
    checkout = next(s for s in guard["steps"] if s.get("uses", "").startswith("actions/checkout"))
    assert checkout["with"] == {"fetch-depth": 0}
    verify = [s for s in guard["steps"] if "merge-base --is-ancestor" in s.get("run", "")]
    assert len(verify) == 1
    runs = "\n".join(s.get("run", "") for s in guard["steps"])
    assert "ci-verdict" not in runs
    assert "gh " not in runs
    assert not any("|| true" in s.get("run", "") for s in guard["steps"])


@pytest.mark.parametrize(
    ("tag", "passes"),
    [("annotated", True), ("moved", False), ("lightweight", False), ("off main", False)],
)
def test_the_release_guard_judges_the_tag_it_fetched(tmp_path, tag, passes):
    """The step itself, in a checkout whose own tag is stale: what it fetches is what it judges,
    and that has to be the commit that is checked out, as an annotated tag, on main."""
    (step,) = (s for s in RELEASE["jobs"]["guard"]["steps"] if "merge-base" in s.get("run", ""))
    origin, work = TmpGitRepo(tmp_path / "origin"), tmp_path / "work"
    origin.write("x", "1")
    released = origin.commit("the release")
    if tag == "off main":
        origin.git("checkout", "-q", "-b", "side")
        origin.write("x", "2")
        released = origin.commit("not on main")
    origin.git("tag", "-a", "v1.0.0", "-m", "as pushed")
    env = git_env(tmp_path)
    subprocess.run(["git", "clone", "-q", str(origin.root), str(work)], check=True, env=env)
    checkout = ["git", "-C", str(work), "checkout", "-q", "--detach", released]
    subprocess.run(checkout, check=True, env=env)
    if tag == "moved":
        origin.write("x", "3")
        origin.commit("another commit of main")
    if tag in ("moved", "lightweight"):
        kind = ["-a", "-m", "again"] if tag == "moved" else []
        origin.git("tag", "-f", *kind, "v1.0.0")
        fetch = ["git", "-C", str(work), "fetch", "-q", "origin", "main"]
        subprocess.run(fetch, check=True, env=env)
    ran = subprocess.run(
        ["bash", "-e", "-o", "pipefail", "-c", step["run"]],
        cwd=work,
        env=env | {"TAG": "v1.0.0"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert (ran.returncode == 0) is passes, ran.stdout + ran.stderr


def test_docs_hold_back_the_release_page_and_not_the_upload():
    """A hiccup packing a docs tarball must not block the one step that cannot be taken back; a
    file that is not there is an error, never a warning."""
    jobs = RELEASE["jobs"]
    assert set(jobs["publish"]["needs"]) == {"guard", "build"}
    assert set(jobs["github-release"]["needs"]) == {"guard", "build", "docs"}
    uploads = [
        step
        for job in jobs.values()
        for step in job["steps"]
        if "upload-artifact" in step.get("uses", "")
    ]
    assert len(uploads) == 3
    assert all(step["with"]["if-no-files-found"] == "error" for step in uploads)


def test_a_release_publishes_only_after_its_measured_results_were_checked():
    """The guard fetches them, and everything that publishes waits for it; the docs and the
    release carry the guard's file."""
    jobs = RELEASE["jobs"]
    (fetch,) = (s for s in jobs["guard"]["steps"] if "conformance_results" in s.get("run", ""))
    assert 'release --tag "$TAG"' in fetch["run"]
    assert fetch["if"] == "steps.check.outputs.is_release == 'true'"
    for name in ("publish", "github-release", "docs"):
        assert "guard" in jobs[name]["needs"], name
    for name in ("docs", "github-release"):
        taken = [s["with"]["name"] for s in jobs[name]["steps"] if "download" in s.get("uses", "")]
        assert "conformance-results" in taken, name
    build = next(s for s in jobs["docs"]["steps"] if "sphinx-build" in s.get("run", ""))
    assert build["env"] == {"OTTO_CONFORMANCE_RESULTS": "reports/conformance-results.json"}
    assert "conformance-results.json" in jobs["github-release"]["steps"][-1]["run"]


def test_a_head_that_needs_no_local_gate_gets_it_from_a_workflow_that_never_runs_its_code():
    """Once CI passes on a pull request, a workflow_run workflow posts local-gate through
    stamp-ungated, from main's checkout, for a Dependabot-only head or a plan that stamps no
    lane (a fork included: it fetches the head as objects, never checks it out)."""
    assert not (_WORKFLOWS / "dependabot-local-gate.yml").exists()
    stamp = yaml.safe_load((_WORKFLOWS / "local-gate-stamp.yml").read_text())
    assert stamp["name"] == "Local-gate stamp"
    # PyYAML reads the bare `on:` key as True
    assert stamp[True] == {"workflow_run": {"workflows": [CI["name"]], "types": ["completed"]}}
    [job] = stamp["jobs"].values()
    for clause in (
        f"github.event.workflow_run.path == '.github/workflows/{local_gate_status.WORKFLOW}'",
        "github.event.workflow_run.event == 'pull_request'",
        "github.event.workflow_run.conclusion == 'success'",
    ):
        assert clause in job["if"]
    assert "dependabot" not in job["if"], "every pull request's run is judged"
    assert job["permissions"] == {
        "contents": "read",
        "pull-requests": "read",
        "statuses": "write",
    }
    checkout = next(s for s in job["steps"] if s.get("uses", "").startswith("actions/checkout"))
    # main's scripts, never the pull request's, no credentials left behind, and the history
    # the merge base needs
    assert checkout["with"] == {"persist-credentials": False, "fetch-depth": 0}
    assert "ref" not in checkout["with"]
    [run] = [s["run"] for s in job["steps"] if "stamp-ungated" in s.get("run", "")]
    assert run.startswith("uv run --no-project --with tomli python scripts/local_gate_status.py ")
    assert "stamp-ungated " in run
    assert '--sha "$HEAD_SHA"' in run, "the head's sha reaches the command through the environment"
    [step] = [x for x in job["steps"] if "stamp-ungated" in x.get("run", "")]
    assert step["env"] == {
        "GH_TOKEN": "${{ github.token }}",
        "HEAD_SHA": "${{ github.event.workflow_run.head_sha }}",
    }
    assert "env" not in job, "the token is the last step's alone"
    assert "|| true" not in run


def test_nightly_has_a_dashboard_soak_job_the_failure_report_watches():
    job = NIGHTLY["jobs"]["dashboard-soak"]
    assert any(s.get("run") == "make dashboard-soak" for s in job["steps"])
    assert "dashboard-soak" in NIGHTLY["jobs"]["report-failure"]["needs"]


def _days_of(cron: str) -> "set[int]":
    """The days of the week *cron* runs on, Sunday being 0: a list of days and of ranges."""
    days = cron.split()[4]
    found: "set[int]" = set()
    for part in ("0-6" if days == "*" else days).split(","):
        first, _, last = part.partition("-")
        found |= {day % 7 for day in range(int(first), int(last or first) + 1)}
    return found


def _word_for(schedule: str) -> str:
    """What `bed-lanes` asks for in a run that the line *schedule* started; empty is no line."""
    said = NIGHTLY["jobs"]["bed-lanes"]["with"]["lanes"]
    found = re.fullmatch(
        r"\$\{\{ github\.event\.schedule == '([^']+)' && '(\w+)' \|\| '(\w+)' \}\}", said
    )
    assert found, said
    return found[2] if schedule == found[1] else found[3]


def test_every_day_has_one_line_of_the_schedule_and_one_day_the_weekly_lanes():
    """Two lines on one day are two whole runs; a day without one, or a line that `bed-lanes`
    spells otherwise, is a night that runs nothing or never the weekly lanes, and says nothing."""
    lines = [entry["cron"] for entry in NIGHTLY[True]["schedule"]]
    days = [day for line in lines for day in sorted(_days_of(line))]
    assert sorted(days) == list(range(7))
    assert {tuple(line.split()[:4]) for line in lines} == {("0", "6", "*", "*")}
    asked = {line: _word_for(line) for line in lines}
    assert sorted(asked.values()) == ["nightly", "weekly"]
    weekly = next(line for line, word in asked.items() if word == "weekly")
    assert len(_days_of(weekly)) == 1
    assert _word_for("") == "nightly", "a run by hand"
    assert set(asked.values()) == set(NIGHTS)


def test_no_other_nightly_job_reads_which_line_started_the_run():
    """Each of them runs on all seven nights."""
    for name, job in NIGHTLY["jobs"].items():
        assert name == "bed-lanes" or "github.event.schedule" not in str(job), name


def test_the_nightly_asks_github_for_the_old_kernels_releases_and_nothing_waits_for_it():
    """The jobs that use those files have them from a cache, so this is the only check of them."""
    job = NIGHTLY["jobs"]["kmodcov-releases"]
    assert job["permissions"] == {"contents": "read"}
    assert any("python -m scripts.audit_kmodcov_releases" in s.get("run", "") for s in job["steps"])
    assert "actions/cache" not in str(job)
    assert "continue-on-error" not in str(job)
    assert [n for n, j in NIGHTLY["jobs"].items() if "kmodcov-releases" in j.get("needs", [])] == [
        "report-failure"
    ]


def test_nightly_calls_the_bed_workflow_for_its_lanes_and_nothing_waits_for_it():
    """No lane is named in nightly.yml (`nightly` and `weekly` are hosted.py's words for them), no
    other job waits for the called run, and the failure report waits for it, so that a red lane
    files the issue."""
    called = NIGHTLY["jobs"]["bed-lanes"]
    assert called["uses"] == "./.github/workflows/bed.yml"
    assert list(called["with"]) == ["lanes"]
    assert called["permissions"] == {"contents": "read", "packages": "read", "statuses": "read"}
    assert "needs" not in called
    for name, job in NIGHTLY["jobs"].items():
        waits = job.get("needs", [])
        waits = [waits] if isinstance(waits, str) else waits
        assert "bed-lanes" not in waits or name == "report-failure", name
    assert "bed-lanes" in NIGHTLY["jobs"]["report-failure"]["needs"]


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


def test_nightly_unit_matrix_renders_one_row_for_each_session():
    job = NIGHTLY["jobs"]["unit-matrix"]
    rows = matrix_rows(job)
    unit = [f"{_UNIT_SESSION}-3.{minor}" for minor in range(11, 15)]
    primary = [f"{session}-3.10" for session in _primary_sessions()]
    expected = [*primary, *unit, "tests_hostless_e2e-3.14"]
    assert sorted(row["sessions"] for row in rows) == sorted(expected)
    assert all(row["sessions"].endswith(f"-{row['python-version']}") for row in rows)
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


# certificate -> (its contexts, the needs that must succeed, the needs that may be skipped:
# the repeat, and on the primary the host-record lane)
CERTIFICATES = {
    "hostless-primary": (
        ["tests_hostless-3.10"],
        ["gate-admission", "tests-primary", "coverage-hostless", "budget-scope"],
        ["repeat-primary", "host-record"],
    ),
    "hostless-canary": (
        ["tests_hostless-3.14"],
        ["gate-admission", "tests-canary"],
        ["repeat-canary"],
    ),
    "hostless-interior": (
        ["tests_hostless-3.11", "tests_hostless-3.12", "tests_hostless-3.13"],
        ["gate-admission", "tests"],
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
    assert job["if"].startswith("always() && ")
    assert CI["jobs"][skippable[0]]["if"] == "github.event_name == 'pull_request'"
    for name in skippable[1:]:
        assert CI["jobs"][name]["if"] == "needs.budget-scope.outputs.host_record == 'true'"
    (step,) = job["steps"]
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


_GUARDS_SESSION = "tests_hostless_guards"


def _fold_sessions() -> "list[str]":
    """The primary's instrumented sessions, from their one home: the Makefile's fold list."""
    return makefile_variable(_MAKEFILE, "HOSTLESS_FOLD_SESSIONS").split()


def _primary_sessions() -> "list[str]":
    """Every session CI runs on the primary: the fold's, then the guards, which record nothing."""
    return [*_fold_sessions(), _GUARDS_SESSION]


def _nox_sessions() -> "list[str]":
    """The three hostless sessions, as nightly and `make nox-hostless` run them whole."""
    return makefile_variable(_MAKEFILE, "HOSTLESS_NOX_SESSIONS").split()


def test_every_list_of_the_primarys_sessions_is_the_fold_list_and_the_guards():
    """CI's primary matrix, the partition pin's list and nightly's 3.10 rows are the sessions the
    fold combines and the guards: a session uploaded but not folded would leave the floor judged
    on part of what was recorded, and one that nightly lacks would never be repeated there."""
    assert _fold_sessions(), "the fold names no session"
    sessions = set(_primary_sessions())
    assert set(CI["jobs"]["tests-primary"]["strategy"]["matrix"]["session"]) == sessions
    nightly = [
        row["sessions"].removesuffix("-3.10")
        for row in matrix_rows(NIGHTLY["jobs"]["unit-matrix"])
        if row["python-version"] == "3.10"
    ]
    assert sorted(nightly) == sorted(sessions)
    assert set(_PRIMARY_CI_SESSIONS) == sessions


def test_the_primary_runs_the_whole_sessions_with_the_unit_session_as_its_two_parts():
    """`make nox-hostless` runs the whole unit session on every Python; CI's primary leg runs
    it as two parts, each uploading its own data. Two lists, one decision: CI's sessions are
    the other list with the unit session replaced by its parts, in place."""
    whole = _nox_sessions()
    assert whole.count(_UNIT_SESSION) == 1, whole
    expected = [p for s in whole for p in (_UNIT_PARTS if s == _UNIT_SESSION else (s,))]
    assert _primary_sessions() == expected
    assert not set(_UNIT_PARTS) & set(whole), "a part is not a session `make nox-hostless` runs"


def test_the_instrumented_legs_check_the_data_file_then_upload_it_and_the_fold_downloads_it():
    primary = CI["jobs"]["tests-primary"]
    sessions = primary["strategy"]["matrix"]["session"]
    assert sessions == _primary_sessions()
    assert _expand("tests-primary", primary) == [f"{s}-3.10" for s in sessions]
    steps = primary["steps"]
    runs = [s.get("run", "") for s in steps]
    assert "uv run nox -s ${{ matrix.session }}-3.10" in runs
    check = runs.index("test -f reports/coverage/.coverage")
    assert steps[check]["name"] == "the session's combined data exists"
    upload = next(
        i for i, s in enumerate(steps) if s.get("uses", "").startswith("actions/upload-artifact@")
    )
    assert check < upload
    # The guards write no data file: both steps would fail on that leg, and on no other.
    recorded = f"matrix.session != '{_GUARDS_SESSION}'"
    assert [s.get("if") for s in steps] == [
        recorded if i in (check, upload) else None for i in range(len(steps))
    ]
    assert steps[upload]["with"] == {
        "name": "coverage-${{ matrix.session }}-3.10",
        "path": "reports/coverage/.coverage*",
        "include-hidden-files": True,
        "if-no-files-found": "error",
    }
    canary = CI["jobs"]["tests-canary"]
    assert _expand("tests-canary", canary) == [
        "tests_hostless_unit-3.14",
        "tests_hostless_e2e-3.14",
    ]
    assert not any("upload-artifact" in s.get("uses", "") for s in canary["steps"])
    fold = CI["jobs"]["coverage-hostless"]
    assert fold["needs"] == ["gate-admission", "tests-primary"]
    download = next(
        s for s in fold["steps"] if s.get("uses", "").startswith("actions/download-artifact@")
    )
    assert download["with"] == {"pattern": "coverage-*", "path": "reports/coverage/hostless"}
    fold_runs = [s.get("run", "") for s in fold["steps"]]
    assert "uv python install 3.10" in fold_runs
    assert fold_runs[-1] == "make coverage-hostless-fold"


def test_report_failure_needs_every_job():
    others = set(CI["jobs"]) - {"report-failure"}
    assert set(CI["jobs"]["report-failure"]["needs"]) == others


# --- the import-budget gate -------------------------------------------------


def _step_runs(job: dict) -> "list[str]":
    return [s["run"] for s in job["steps"] if "run" in s]


def test_the_budget_scope_job_asks_gate_scope_and_the_delta_s_base_tag_verb_and_names_no_path():
    job = CI["jobs"]["budget-scope"]
    assert job["needs"] == ["gate-admission"]
    assert set(job["outputs"]) == {
        *("run", "every_python", "host_record", "tag", "base", "head", "trusted")
    }
    runs = "\n".join(_step_runs(job))
    # gate_scope imports gate_stamp_common, which imports tomli on 3.10, and
    # the delta's base-tag verb reads cliff.toml's release tags through
    # release_events, which imports it too.
    assert "uv run --no-project --with tomli python scripts/gate_scope.py --budget-eligible" in runs
    assert "python scripts/gate_scope.py --host-record-eligible" in runs
    assert "uv run --no-project --with tomli python scripts/import_budget_delta.py base-tag" in runs
    assert "0000000000000000000000000000000000000000" in runs, "a push that has no parent"
    assert "src/" not in runs, "which paths matter is gate_scope's decision, not the workflow's"
    assert "pyproject" not in runs


_ENDS, _MIDDLE = "import-budget-delta", "import-budget-delta-interior"


def test_the_two_budget_jobs_hold_every_python_once_and_the_first_its_two_ends():
    """A Python in neither job would be measured by no run, and no run would say so."""
    supported = (CHECKOUT_ROOT / ".python-versions").read_text().split()
    ends, middle = (CI["jobs"][name]["strategy"]["matrix"]["python"] for name in (_ENDS, _MIDDLE))
    assert ends == [supported[0], supported[-1]]
    assert middle == supported[1:-1]


def _runs_when(condition: str, answers: "dict[str, str]", *, cancelled: bool = False) -> bool:
    """Whether GitHub starts a job with *condition*: each ``needs`` value is taken from *answers*
    ('' when it is not there, as on GitHub), and a job after one that did not succeed runs only
    when its condition calls a status function."""
    asked = re.search(r"\b(always|failure|cancelled|success)\(", condition)
    results = [value for name, value in answers.items() if name.endswith(".result")]
    if not asked and (cancelled or any(value != "success" for value in results)):
        return False
    text = re.sub(
        r"needs\.([\w-]+\.(?:outputs\.)?\w+)", lambda m: repr(answers.get(m[1], "")), condition
    )
    text = text.replace("!cancelled()", repr(not cancelled)).replace("always()", "True")
    python = text.replace("&&", "and").replace("||", "or")
    return bool(eval(python, {"__builtins__": {}}))  # noqa: S307 -- a condition of our own ci.yml


_NEEDED = {
    "gate-admission.result": "success",
    "gate-admission.outputs.tested_by": "",
    "budget-scope.result": "success",
    "budget-scope.outputs.run": "true",
    "budget-scope.outputs.every_python": "false",
    f"{_ENDS}.result": "success",
}


@pytest.mark.parametrize(
    ("changes", "runs"),
    [
        ({}, False),
        ({f"{_ENDS}.result": "failure"}, True),
        ({"budget-scope.outputs.every_python": "true"}, True),
        ({"budget-scope.outputs.every_python": "true", f"{_ENDS}.result": "failure"}, True),
        # not needed at all: the first job is skipped, whatever the other answer is
        (
            {
                "budget-scope.outputs.run": "false",
                "budget-scope.outputs.every_python": "true",
                f"{_ENDS}.result": "skipped",
            },
            False,
        ),
        # main, when the pull request's run tested exactly this code
        (
            {
                "gate-admission.outputs.tested_by": "a run",
                "budget-scope.result": "skipped",
                f"{_ENDS}.result": "skipped",
            },
            False,
        ),
        ({"gate-admission.result": "failure", f"{_ENDS}.result": "failure"}, False),
        ({"budget-scope.result": "failure", f"{_ENDS}.result": "failure"}, False),
    ],
)
def test_the_middle_pythons_follow_a_red_end_or_a_change_that_needs_every_python(changes, runs):
    job = CI["jobs"][_MIDDLE]
    assert job["needs"] == ["gate-admission", "budget-scope", _ENDS]
    answers = {**_NEEDED, **changes}
    assert _runs_when(job["if"], answers) is runs
    assert not _runs_when(job["if"], answers, cancelled=True)


@pytest.mark.parametrize(
    ("event", "yes", "answers"),
    [
        ("pull_request", "--budget-eligible", ("true", "false", "false")),
        ("pull_request", "--budget-every-python", ("false", "true", "false")),
        ("pull_request", "--host-record-eligible", ("false", "false", "true")),
        ("push", "--budget-eligible", ("true", "true", "false")),
        ("push", "--host-record-eligible", ("false", "true", "true")),
    ],
)
def test_each_scope_answer_comes_from_its_own_question_and_a_push_measures_every_python(
    tmp_path, event, yes, answers
):
    """The step is run with a ``uv`` that says yes to the one question *yes*."""
    job = CI["jobs"]["budget-scope"]
    [step] = [s for s in job["steps"] if s.get("id") == "scope"]
    assert step["env"]["EVENT_NAME"] == "${{ github.event_name }}"
    uv = tmp_path / "uv"
    uv.write_text(
        f'#!/bin/sh\ncase " $* " in *" {yes} "*) echo run=true ;; *) echo run=false ;; esac\n'
    )
    uv.chmod(0o755)
    output = tmp_path / "output"
    env = {
        "PATH": f"{tmp_path}:/usr/bin:/bin",
        "GITHUB_OUTPUT": str(output),
        "EVENT_NAME": event,
        "BASE": "a",
        "HEAD": "b",
    }
    subprocess.run(["bash", "-e", "-c", step["run"]], env=env, check=True)
    written = dict(line.split("=", 1) for line in output.read_text().splitlines())
    names = ("run", "every_python", "host_record")
    assert tuple(written[name] for name in names) == answers
    for name in names:
        assert job["outputs"][name] == f"${{{{ steps.scope.outputs.{name} }}}}"


def test_the_budget_legs_run_only_when_the_scope_job_says_so_and_never_fail_fast():
    first = CI["jobs"][_ENDS]
    assert first["needs"] == ["gate-admission", "budget-scope"]
    assert first["if"] == "needs.budget-scope.outputs.run == 'true'"
    for name in (_ENDS, _MIDDLE):
        job = CI["jobs"][name]
        assert job["strategy"]["fail-fast"] is False
        assert _expand(name, job) == [
            f"import-budget-delta ({m})" for m in job["strategy"]["matrix"]["python"]
        ]
        assert job["steps"] == first["steps"], "the same measurement on every Python"
    job = first
    # A green leg does not show which two commits it compared, that the image version in the
    # cache key was empty, or that a red one would lose its report.
    steps = job["steps"]
    assert steps[0]["with"]["ref"] == "${{ needs.budget-scope.outputs.head }}"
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
    assert upload["with"]["path"] == "reports/budget/"


_GREEN = {
    # needed, every Python needed, the two ends, the middle
    ("false", "false", "skipped", "skipped"),
    ("false", "true", "skipped", "skipped"),
    ("true", "false", "success", "skipped"),
    ("true", "true", "success", "success"),
}


def test_the_budget_certificate_is_green_for_these_results_only():
    """A skipped required check counts as passing, so the certificate always runs, and an answer
    that is missing is red: it would otherwise pass for a budget nobody needs."""
    job = CI["jobs"]["import-budget"]
    assert job["needs"] == ["gate-admission", "budget-scope", _ENDS, _MIDDLE]
    for name in _NEEDED:
        for answer in ("", "success", "failure", "skipped", "true", "false"):
            # only a push whose code was tested skips it; any other answer is judged
            tested = name == "gate-admission.outputs.tested_by" and bool(answer)
            for cancelled in (False, True):
                answers = {**_NEEDED, name: answer}
                assert _runs_when(job["if"], answers, cancelled=cancelled) is not tested, name
    assert "import-budget" in _required()
    (step,) = job["steps"]
    assert step["env"] == {
        "ADMISSION": "${{ needs.gate-admission.result }}",
        "SCOPE": "${{ needs.budget-scope.result }}",
        "NEEDED": "${{ needs.budget-scope.outputs.run }}",
        "EVERY_PYTHON": "${{ needs.budget-scope.outputs.every_python }}",
        "ENDS": f"${{{{ needs.{_ENDS}.result }}}}",
        "MIDDLE": f"${{{{ needs.{_MIDDLE}.result }}}}",
    }

    def green(admission: str, scope: str, *results: str) -> bool:
        names = ("NEEDED", "EVERY_PYTHON", "ENDS", "MIDDLE")
        env = {"ADMISSION": admission, "SCOPE": scope, **dict(zip(names, results, strict=True))}
        done = subprocess.run(
            ["bash", "-e", "-c", step["run"]], env=env, capture_output=True, text=True, check=False
        )
        assert done.returncode == 0 or done.stderr, "a red certificate says what it saw"
        return done.returncode == 0

    answers, results = ("true", "false", ""), ("success", "failure", "cancelled", "skipped")
    for row in itertools.product(answers, answers, results, results):
        assert green("success", "success", *row) is (row in _GREEN), row
    for row in _GREEN:
        for bad in ("failure", "cancelled", "skipped"):
            assert not green(bad, "success", *row), (bad, row)
            assert not green("success", bad, *row), (bad, row)
