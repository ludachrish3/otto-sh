"""CI's admission job, the release guard and the nightly dashboard soak.

``gate-admission`` is CI's first job: on a pull request it waits for the
``local-gate`` commit status the local gate posted for the head, and every
other job ``needs:`` it, so no validation runs for a head nobody gated.
"""

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from otto.interpreter_identity import interpreter_identity
from scripts import local_gate_status, source_mtimes
from tests._fixtures import suite_caches
from tests._fixtures.gha_matrix import expand_names as _expand
from tests._fixtures.gha_matrix import matrix_rows, render
from tests._fixtures.gitrepo import git_env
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
SAVE_ACTION = yaml.safe_load(
    (CHECKOUT_ROOT / ".github/actions/bytecode-save/action.yml").read_text()
)


def _required() -> list[str]:
    return json.loads((CHECKOUT_ROOT / ".github/required_contexts.json").read_text())


AWAITS = "env.AWAIT_LOCAL_GATE == 'true'"
SKIPS = "env.AWAIT_LOCAL_GATE != 'true'"


def test_gate_admission_runs_on_every_event_and_polls_only_when_it_awaits_the_status():
    job = CI["jobs"]["gate-admission"]
    assert "if" not in job
    assert job["timeout-minutes"] == 8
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


def test_only_a_pull_request_dependabot_did_not_author_awaits_the_status():
    """One expression decides whether admission waits, and every step reads it.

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
    conditions = [s["if"] for s in job["steps"]]
    assert conditions == [SKIPS] + [AWAITS] * (len(conditions) - 1)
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


def test_report_failure_waits_for_the_admission_job():
    assert "gate-admission" in CI["jobs"]["report-failure"]["needs"]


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
        ["gate-admission", "tests-primary", "coverage-hostless", "budget-scope"],
        ["repeat-primary", "host-record"],
    ),
    "hostless-canary": (
        ["tests_hostless-3.15"],
        ["gate-admission", "tests-canary"],
        ["repeat-canary"],
    ),
    "hostless-interior": (
        [
            "tests_hostless-3.11",
            "tests_hostless-3.12",
            "tests_hostless-3.13",
            "tests_hostless-3.14",
        ],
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
    assert job["if"] == "always()"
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


def test_canary_collection_runs_without_coverage():
    runs = _step_runs(NIGHTLY["jobs"]["python-canary"])
    [collect] = [
        line for run in runs for line in run.splitlines() if "pytest --collect-only" in line
    ]
    assert "--no-cov" in collect.split()


def test_the_primary_legs_check_the_data_file_then_upload_it_and_the_fold_downloads_it():
    primary = CI["jobs"]["tests-primary"]
    sessions = primary["strategy"]["matrix"]["session"]
    assert sessions == _fold_sessions()
    assert _expand("tests-primary", primary) == [f"{s}-3.10" for s in sessions]
    steps = primary["steps"]
    runs = [s.get("run", "") for s in steps]
    run = (
        "uv run nox -s ${{ matrix.session }}-3.10 -- -o "
        '"$(uv run python scripts/coverage_data_only.py)"'
    )
    assert run in runs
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
    assert fold["needs"] == ["gate-admission", "tests-primary"]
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


_NAMING = "Name the bytecode cache (leg, exact interpreter, pytest, week)"
"""The setup action's step that computes the bytecode cache's key and directory."""


def test_the_bytecode_cache_is_keyed_by_leg_interpreter_and_pytest_and_saved_on_main_only():
    """A restored cache may come only from the same leg, interpreter build and pytest.

    The restore prefix is what admits an older cache, so everything that
    decides whether bytecode is usable at all must be in it: the interpreter
    build, and pytest's code and configuration (source_mtimes records both
    in the manifest and distrusts a cache written under another). The
    lockfile is in no key: a dependency bump that leaves pytest alone
    changes no bytecode, and keyed on it every such bump made every leg cold.
    The sources are in no key either, because source_mtimes decides per
    file; the week ends the full key, so `main` saves one cache per saving
    leg per week for each state of the rest of the key, and not one per
    landing. Pull requests restore and never save, so they cannot fill the
    cache quota.
    """
    steps = {step["name"]: step for step in ACTION["runs"]["steps"]}
    naming = steps[_NAMING]
    prefix_line = next(line for line in naming["run"].splitlines() if 'prefix="' in line)
    for part in (
        *("runner.os", "runner.arch", "inputs.bytecode-scope"),
        *("$interpreter", "$rewriter", "$config"),
    ):
        assert part in prefix_line, part
    assert "uv.lock" not in naming["run"], "the lockfile decides no bytecode"
    assert "$lock" not in prefix_line
    # The tool that distrusts a manifest of another configuration or pytest
    # names them, in the environment the tests run in, where it finds pytest.
    assert "config=$(uv run python scripts/source_mtimes.py config | cut -c1-16)" in naming["run"]
    assert (
        "rewriter=$(uv run python scripts/source_mtimes.py rewriter | cut -c1-16)" in naming["run"]
    )
    assert "$week" not in prefix_line
    assert '"key=$prefix$week"' in naming["run"]
    assert "week=$(date -u +%G-W%V)" in naming["run"]
    assert "ls-files" not in naming["run"], "a key per source tree is a cache per landing"

    reading = steps["Restore the bytecode cache"]
    assert reading["uses"].startswith("actions/cache/restore@")
    assert reading["id"] == "bytecode-restore"
    # ... and it uses what the naming step computed, nothing else.
    assert reading["with"] == {
        "path": "${{ steps.bytecode.outputs.dir }}",
        "key": "${{ steps.bytecode.outputs.key }}",
        "restore-keys": "${{ steps.bytecode.outputs.prefix }}",
    }
    assert 'echo "prefix=$prefix" >> "$GITHUB_OUTPUT"' in naming["run"]
    assert naming["id"] == "bytecode"

    names = list(steps)
    sync = "Give unchanged sources the times the restored bytecode was written under"
    assert names.index(sync) > names.index(reading["name"]) > names.index(naming["name"])
    assert all(
        steps[name]["if"] == "inputs.bytecode-scope != ''"
        for name in (naming["name"], reading["name"], sync)
    )
    # The setup action saves nothing: a save must follow the tests. It hands
    # the leg the key to save under, which is the restore's own key on `main`
    # when that key was not there, and empty everywhere else.
    on_the_directory = [
        step["uses"]
        for step in ACTION["runs"]["steps"]
        if "uses" in step and "steps.bytecode." in json.dumps(step)
    ]
    assert on_the_directory == [reading["uses"]]
    assert ACTION["outputs"]["bytecode-dir"]["value"] == "${{ steps.bytecode.outputs.dir }}"
    assert ACTION["outputs"]["bytecode-save-key"]["value"] == (
        "${{ github.ref == 'refs/heads/main'"
        " && steps.bytecode-restore.outputs.cache-hit != 'true'"
        " && steps.bytecode.outputs.key || '' }}"
    )


def test_the_bytecode_key_names_the_interpreter_as_every_cache_and_record_does():
    """The key's interpreter is the shared answer to which interpreter this is, asked of the leg's.

    The step's own line runs here with the session's interpreter as the
    leg's: what it keys on is ``otto.interpreter_identity``'s answer, the
    build by value, and not a spelling of its own (``python -VV``) that
    another site would have to match.
    """
    naming = {step["name"]: step for step in ACTION["runs"]["steps"]}[_NAMING]
    [line] = [line for line in naming["run"].splitlines() if line.startswith("interpreter=")]
    keyed = subprocess.run(
        ["bash", "-c", f'{line}\necho "$interpreter"'],
        cwd=CHECKOUT_ROOT,
        env={"python": sys.executable, "PATH": os.environ["PATH"]},
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    expected = hashlib.sha256((interpreter_identity() + "\n").encode()).hexdigest()[:16]
    assert keyed == expected


def test_the_rewrite_configuration_is_set_in_a_file_the_digest_reads_or_nowhere(tmp_path):
    """``-o enable_assertion_pass_hook=...`` on a command line would escape the manifest.

    ``source_mtimes.rewrite_config`` reads pytest's configuration files. A
    lane that set the option on its command line would write bytecode under
    a configuration the manifest does not record, into the cache every other
    run restores.
    """
    option = "enable_assertion_pass_hook"
    spelled = subprocess.run(
        ["git", "grep", "-l", "-F", option, "--", "."],
        cwd=CHECKOUT_ROOT,
        env=git_env(tmp_path),
        capture_output=True,
        text=True,
        check=False,
    ).stdout.split()
    explains = {
        "docs/contributing.md",
        "scripts/source_mtimes.py",
        "tests/unit/scripts/test_source_mtimes.py",
        "tests/unit/test_ci_gate_admission.py",
    }
    elsewhere = [
        path
        for path in spelled
        if path not in explains and Path(path).name not in source_mtimes.CONFIG_FILES
    ]
    assert elsewhere == []
    assert explains <= set(spelled), "git grep found none of the files that name the option"


_SAVING_JOBS = ("tests-primary", "tests-canary", "tests")
"""The legs that run a lane's whole selection, so their bytecode is the lane's."""


def test_the_bytecode_cache_is_pruned_under_its_manifest_and_then_saved_after_the_tests():
    """What is saved is what the next restore keeps.

    A run compiles the standard library, the installed packages and its own
    scratch files into the cache directory. ``actions/cache`` saved all of it
    when the job ended, and the sync of every later job deleted it on arrival
    (568 of 761 files in one measured cache). The save is therefore a step of
    its own, after the tests, behind a prune by the sync's own rule.
    """
    prune, save = SAVE_ACTION["runs"]["steps"]
    assert prune["run"] == (
        'uv run python scripts/source_mtimes.py prune --cache "${{ inputs.dir }}"'
    )
    assert prune["shell"] == "bash"
    assert save["uses"].startswith("actions/cache/save@")
    assert save["with"] == {"path": "${{ inputs.dir }}", "key": "${{ inputs.key }}"}
    # Nothing runs when the setup action named no key: any ref but `main`, or
    # a week whose cache exists, where a second save could only be refused.
    assert prune["if"] == save["if"] == "inputs.key != ''"
    assert sorted(SAVE_ACTION["inputs"]) == ["dir", "key"]

    saving = {
        job_id: [s for s in job["steps"] if s.get("uses") == "./.github/actions/bytecode-save"]
        for job_id, job in CI["jobs"].items()
    }
    assert sorted(job_id for job_id, found in saving.items() if found) == sorted(_SAVING_JOBS)
    for job_id in _SAVING_JOBS:
        steps = CI["jobs"][job_id]["steps"]
        (step,) = saving[job_id]
        # Last, so every step that compiles is behind it and a failed save
        # cannot skip one; no `if`, so a red leg saves nothing.
        assert steps[-1] is step, job_id
        assert "if" not in step, job_id
        assert steps[1]["id"] == "setup", job_id
        assert step["with"] == {
            "key": "${{ steps.setup.outputs.bytecode-save-key }}",
            "dir": "${{ steps.setup.outputs.bytecode-dir }}",
        }, job_id
    # A repeat leg runs only the changed files and only on a pull request: it
    # restores its lane's cache and has nothing of its own to save.
    assert all(
        CI["jobs"][job_id]["if"] == "github.event_name == 'pull_request'"
        for job_id in LEG_JOBS
        if job_id not in _SAVING_JOBS
    )


def test_the_bytecode_cache_directory_is_asked_of_the_suite_and_named_once():
    """The steps cache and sync the directory the suite compiles into, whatever the environment.

    One step asks ``suite_caches`` for it, by the command the make targets
    use, and the others take that step's output. No step restates the path:
    a copy would miss the rule that a job's own ``PYTHONPYCACHEPREFIX`` wins,
    and restore and save a directory the suite never uses.
    """
    steps = {step["name"]: step for step in ACTION["runs"]["steps"]}
    naming = steps[_NAMING]
    asked = makefile_variable(_MAKEFILE, "SUITE_CACHES") + " path bytecode"
    assert asked == "uv run python -m tests._fixtures.suite_caches path bytecode"
    assert f"dir=$({asked})\n" in naming["run"]
    assert 'echo "dir=$dir" >> "$GITHUB_OUTPUT"' in naming["run"]
    for action in (ACTION, SAVE_ACTION):
        restated = suite_caches.bytecode_root({}).name
        assert restated not in json.dumps(action), "the action restates the directory"
        assert "XDG_CACHE_HOME" not in json.dumps(action)

    taken = "${{ steps.bytecode.outputs.dir }}"
    assert steps["Restore the bytecode cache"]["with"]["path"] == taken
    sync = steps["Give unchanged sources the times the restored bytecode was written under"]
    assert sync["run"] == f'uv run python scripts/source_mtimes.py sync --cache "{taken}"'
    for action in (ACTION, SAVE_ACTION):
        assert source_mtimes.MANIFEST_NAME not in json.dumps(action), "the tool names its manifest"


def test_every_leg_restores_the_bytecode_cache_of_its_session():
    """A repeat job restores its lane's cache: same session, same interpreter, same key."""
    scopes = {
        job_id: CI["jobs"][job_id]["steps"][1]["with"].get("bytecode-scope") for job_id in LEG_JOBS
    }
    assert scopes == {
        "tests-primary": "${{ matrix.session }}",
        "repeat-primary": "${{ matrix.session }}",
        "tests-canary": "${{ matrix.session }}",
        "repeat-canary": "${{ matrix.session }}",
        "tests": "tests_hostless_unit",
        "repeat-interior": "tests_hostless_unit",
    }


def test_only_record_jobs_omit_the_reader_toolchains():
    assert ACTION["inputs"]["compilers"]["default"] == "true"
    [install] = [s for s in ACTION["runs"]["steps"] if "gcc-11" in s.get("run", "")]
    assert install["if"] == "inputs.compilers == 'true'"
    for job_id, job in CI["jobs"].items():
        for step in job["steps"]:
            if step.get("uses") == "./.github/actions/hostless-setup":
                expected = "false" if job_id in {"host-record", "import-budget-delta"} else "true"
                assert step["with"].get("compilers", "true") == expected, job_id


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
    assert job["needs"] == ["gate-admission"]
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
    assert job["needs"] == ["gate-admission", "budget-scope"]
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
    assert setup["with"] == {"python": "${{ matrix.python }}", "compilers": "false"}
    records = next(s for s in steps if s.get("id") == "records")
    assert records["env"]["TAG"] == "${{ needs.budget-scope.outputs.tag }}"
    assert 'base-cache-key --base "$TAG" --minor "${{ matrix.python }}"' in records["run"]
    assert "budget-base-$TAG-$provenance-$RUNNER_OS-$RUNNER_ARCH-$ImageVersion" in records["run"]
    key = "${{ steps.records.outputs.key }}"
    path = "reports/budget/${{ needs.budget-scope.outputs.tag }}"
    caches = [s for s in steps if s.get("uses", "").startswith("actions/cache")]
    assert [s["uses"].split("@")[0] for s in caches] == [
        "actions/cache/restore",
        "actions/cache/save",
    ]
    restore, save = caches
    measure = next(s for s in steps if "import_budget_delta.py measure" in s.get("run", ""))
    assert steps.index(records) < steps.index(restore) < steps.index(measure) < steps.index(save)
    assert restore["with"] == {"path": path, "key": key}
    assert save["with"] == {"path": path, "key": key}
    assert save["if"] == "always() && steps.records.outputs.key != ''"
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
    assert job["needs"] == ["gate-admission", "budget-scope", "import-budget-delta"]
    assert job["if"] == "always()"
    assert job["timeout-minutes"] == 5
    (step,) = job["steps"]
    assert step["run"] == (
        'test "${{ needs.gate-admission.result }}" = success'
        ' && test "${{ needs.budget-scope.result }}" = success'
        ' && { test "${{ needs.import-budget-delta.result }}" = success'
        ' || test "${{ needs.import-budget-delta.result }}" = skipped; }'
    )
    assert "import-budget" in _required()
    assert {"budget-scope", "import-budget-delta", "import-budget"} <= set(
        CI["jobs"]["report-failure"]["needs"]
    )
