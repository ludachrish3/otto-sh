"""The lab-bed lanes a change needs on GitHub, and the verdict on them (``scripts/bed/hosted.py``).

The verdict is a pure function, driven here over every combination of what the scope job said,
what the change needs, what each job of the lane did and what the evidence says. The lanes of a
run come from one table. The decisions CI takes in shell (which copy of the file judges, the
union of two lists) are driven through the real command line in a scratch git checkout, with the
step scripts of ``ci.yml`` themselves run under bash.
"""

import itertools
import json
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from scripts import gate_scope
from scripts.bed import hosted
from scripts.local_gate_status import lane_context, lane_description, run_jobs
from scripts.render_chaos_guest_seed import module_kernel_release
from tests._fixtures import kmodcov_nightly_plan as plan
from tests._fixtures.gitrepo import git_env
from tests._fixtures.paths import CHECKOUT_ROOT
from tests.unit.scripts._gate_repos import _git, _repo, _write

pytestmark = pytest.mark.interpreter_agnostic


@pytest.fixture(autouse=True)
def _no_step_summary(monkeypatch):
    """A verdict verb writes its lines to the step summary: never into the runner's own."""
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)


UNIX = "make coverage-bed-unix"
UNIX_NAME = "coverage-bed-unix"
OTHER = "make coverage-bed-guests"
OTHER_NAME = "coverage-bed-guests"
PAIR = json.dumps([[UNIX, UNIX_NAME]])
BOTH = json.dumps([[OTHER, OTHER_NAME], [UNIX, UNIX_NAME]])


def _job(name: str, state: str) -> "dict[str, object]":
    """One job of a run as GitHub lists it, in *state*: a conclusion, or ``not completed``."""
    if state == "not completed":
        return {"name": name, "status": "in_progress", "conclusion": None}
    return {"name": name, "status": "completed", "conclusion": state}


# --- the verdict, over every combination ----------------------------------------------------

_SCOPES = ["success", "failure", ""]
_NEEDS = {"none": "[]", "one": PAIR, "empty": "", "garbage": "not json"}
_JOBS = ["success", "failure", "cancelled", "skipped", "timed_out", "absent", "not completed"]
_EVIDENCE = [None, "success", "failure"]


def _expected_ok(scope: str, needs: str, job: str, evidence: "str | None") -> bool:
    """The rule, spelled out once more and independently of the code."""
    if scope != "success" or needs in ("empty", "garbage"):
        return False
    if needs == "none":
        return True
    if job in ("failure", "timed_out") or evidence == "failure":
        return False
    return job == "success" or evidence == "success"


@pytest.mark.parametrize(
    ("scope", "needs", "job", "evidence"),
    list(itertools.product(_SCOPES, _NEEDS, _JOBS, _EVIDENCE)),
)
def test_the_verdict_over_every_combination(scope, needs, job, evidence):
    jobs = [] if job == "absent" else [_job(f"{UNIX_NAME} (copy 1)", job)]
    shown = {UNIX: evidence} if evidence else {}
    got = hosted.verdict(scope, _NEEDS[needs], jobs, shown)
    assert got.ok is _expected_ok(scope, needs, job, evidence), got.lines
    assert got.lines, "a verdict always says something"


def test_a_lane_that_passed_only_by_its_evidence_says_so():
    got = hosted.verdict("success", PAIR, [], {UNIX: "success"})
    assert got.ok
    assert "evidence" in got.lines[0]
    assert UNIX_NAME in got.lines[0]


def test_a_lane_with_nothing_to_show_says_what_was_missing():
    got = hosted.verdict("success", PAIR, [_job(f"{UNIX_NAME} (copy 1)", "skipped")], {})
    assert not got.ok
    assert "skipped" in got.lines[0]
    assert "no green evidence" in got.lines[0]
    none = hosted.verdict("success", PAIR, [], {})
    assert "no job" in none.lines[0]


def test_the_empty_list_is_green_and_says_the_change_needs_no_lane():
    got = hosted.verdict("success", "[]", [], {})
    assert got.ok
    assert "needs no hosted bed lane" in got.lines[0]


def test_one_failed_copy_of_two_makes_the_lane_red():
    jobs = [_job(f"{UNIX_NAME} (copy 1)", "success"), _job(f"{UNIX_NAME} (copy 2)", "failure")]
    assert not hosted.verdict("success", PAIR, jobs, {UNIX: "success"}).ok
    both = [_job(f"{UNIX_NAME} (copy {n})", "success") for n in (1, 2)]
    assert hosted.verdict("success", PAIR, both, {}).ok


def test_a_passed_copy_beside_a_skipped_one_needs_evidence():
    jobs = [_job(f"{UNIX_NAME} (copy 1)", "success"), _job(f"{UNIX_NAME} (copy 2)", "skipped")]
    assert not hosted.verdict("success", PAIR, jobs, {}).ok
    assert hosted.verdict("success", PAIR, jobs, {UNIX: "success"}).ok


@pytest.mark.parametrize("conclusion", ["action_required", "neutral", "stale", "startup_failure"])
def test_a_conclusion_that_is_not_listed_is_red_even_with_green_evidence(conclusion):
    jobs = [_job(f"{UNIX_NAME} (copy 1)", conclusion)]
    assert not hosted.verdict("success", PAIR, jobs, {UNIX: "success"}).ok


def test_a_job_of_a_called_workflow_is_matched_after_its_caller_prefix():
    jobs = [_job(f"bed-lanes / {UNIX_NAME} (copy 1)", "failure")]
    assert not hosted.verdict("success", PAIR, jobs, {}).ok
    jobs = [_job(f"bed-lanes / {UNIX_NAME} (copy 1)", "success")]
    assert hosted.verdict("success", PAIR, jobs, {}).ok


@pytest.mark.parametrize(
    "name",
    [
        f"{UNIX_NAME}-more (copy 1)",
        f"x{UNIX_NAME} (copy 1)",
        f"{UNIX_NAME} (copy x)",
        f"{UNIX_NAME}",
        f"bed-lanes/{UNIX_NAME} (copy 1)",
    ],
)
def test_a_job_that_is_not_a_copy_of_the_lane_is_not_the_lane(name):
    assert not hosted.verdict("success", PAIR, [_job(name, "success")], {}).ok
    assert hosted.verdict("success", PAIR, [_job(name, "failure")], {UNIX: "success"}).ok


def test_each_needed_lane_is_judged_by_itself():
    jobs = [_job(f"{OTHER_NAME} (copy 1)", "success"), _job(f"{UNIX_NAME} (copy 1)", "failure")]
    got = hosted.verdict("success", BOTH, jobs, {})
    assert not got.ok
    assert [line.split()[0] for line in got.lines] == ["green", "red"]


def test_one_lanes_evidence_beside_another_lanes_failure_is_red():
    jobs = [_job(f"{OTHER_NAME} (copy 1)", "failure")]
    got = hosted.verdict("success", BOTH, jobs, {UNIX: "success"})
    assert not got.ok
    first, second = (line.split()[0] for line in got.lines)
    assert (first, second) == ("red", "green"), "pairs are judged in key order"


def test_one_lanes_evidence_does_not_stand_in_for_a_lane_with_no_job():
    """Evidence is keyed by lane: green evidence for one lane leaves another, with no job, red."""
    got = hosted.verdict("success", BOTH, [], {UNIX: "success"})
    assert not got.ok
    assert [line.split()[0] for line in got.lines] == ["red", "green"]
    swapped = hosted.verdict("success", BOTH, [], {OTHER: "success"})
    assert [line.split()[0] for line in swapped.lines] == ["green", "red"]


def test_a_lane_that_is_not_needed_does_not_hold_the_verdict():
    jobs = [
        _job(f"{UNIX_NAME} (copy 1)", "success"),
        _job("conformance-bed-guests (copy 1)", "failure"),
    ]
    assert hosted.verdict("success", PAIR, jobs, {}).ok


def test_an_unreadable_job_list_is_red_when_a_lane_is_needed_and_green_when_none_is():
    assert not hosted.verdict("success", PAIR, None, {UNIX: "success"}).ok
    assert hosted.verdict("success", "[]", None, {}).ok


@pytest.mark.parametrize(
    "text", ['{"a": "b"}', '[["only one"]]', "[[1, 2]]", '["x"]', '[["a", "b", "c"]]']
)
def test_a_list_that_is_not_pairs_of_strings_is_red(text):
    assert not hosted.verdict("success", text, [], {}).ok


@pytest.mark.parametrize("shown", ["pending", "SUCCESS", ""])
def test_evidence_that_is_neither_success_nor_failure_is_red(shown):
    jobs = [_job(f"{UNIX_NAME} (copy 1)", "success")]
    assert not hosted.verdict("success", PAIR, jobs, {UNIX: shown}).ok


# --- reading the jobs of a run --------------------------------------------------------------


def test_the_jobs_are_one_object_a_line_over_every_page_of_the_latest_attempt():
    seen = []

    def api(endpoint, jq=None, *, paginate=False):
        seen.append((endpoint, jq, paginate))
        return "".join(json.dumps(_job(f"j{n} (copy 1)", "success")) + "\n" for n in range(3))

    jobs = run_jobs(api, "o/r", "42")
    assert [j["name"] for j in jobs] == ["j0 (copy 1)", "j1 (copy 1)", "j2 (copy 1)"]
    assert seen == [("repos/o/r/actions/runs/42/jobs?filter=latest&per_page=100", ".jobs[]", True)]


def test_a_job_list_gh_could_not_give_or_that_is_not_json_is_an_error_with_the_reason():
    def failing(endpoint, jq=None, *, paginate=False):
        raise OSError("gh api x: HTTP 502")

    with pytest.raises(OSError, match="HTTP 502"):
        run_jobs(failing, "o/r", "1")
    with pytest.raises(OSError, match="not JSON"):
        run_jobs(lambda *a, **k: "{oops\n", "o/r", "1")


def test_the_failure_report_and_the_verdict_read_a_runs_jobs_through_the_one_function():
    from scripts import ci_failure_report

    assert hosted.run_jobs is run_jobs
    assert ci_failure_report.run_jobs is run_jobs
    assert ci_failure_report.gh_api is hosted.gh_api


def _argv(*needs: str, scope_result: str = "success", extra: "tuple[str, ...]" = ()) -> "list[str]":
    argv = ["verdict", "--scope-result", scope_result]
    for text in needs:
        argv += ["--needed", text]
    return [*argv, "--repo-slug", "o/r", "--run-id", "7", *extra]


NEEDS_ONE = json.dumps({UNIX: UNIX_NAME})


def test_the_verdict_verb_exits_one_and_writes_the_summary_when_a_lane_failed(
    monkeypatch, tmp_path, capsys
):
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    failed = [_job(f"{UNIX_NAME} (copy 1)", "failure")]
    monkeypatch.setattr(hosted, "run_jobs", lambda api, slug, run_id: failed)
    assert hosted.main(_argv(NEEDS_ONE, "{}")) == 1
    out = capsys.readouterr().out
    assert UNIX_NAME in out
    assert out.strip() in summary.read_text()
    passed = [_job(f"{UNIX_NAME} (copy 1)", "success")]
    monkeypatch.setattr(hosted, "run_jobs", lambda api, slug, run_id: passed)
    assert hosted.main(_argv(NEEDS_ONE)) == 0


def test_the_verdict_verb_joins_the_lists_it_is_given(monkeypatch, capsys):
    """The verdict job makes the union itself, with the function `scope` uses: a lane in
    either list is judged."""
    passed = [_job(f"{UNIX_NAME} (copy 1)", "success")]
    monkeypatch.setattr(hosted, "run_jobs", lambda api, slug, run_id: passed)
    both = _argv(NEEDS_ONE, json.dumps({OTHER: OTHER_NAME}))
    assert hosted.main(both) == 1, "the other list's lane has no job"
    assert OTHER_NAME in capsys.readouterr().out
    assert hosted.main(_argv(json.dumps({OTHER: OTHER_NAME}), NEEDS_ONE)) == 1


def test_the_verdict_verb_says_why_the_jobs_could_not_be_read_and_how_to_go_on(monkeypatch, capsys):
    def refuse(api, slug, run_id):
        raise OSError("gh api x: HTTP 502")

    monkeypatch.setattr(hosted, "run_jobs", refuse)
    assert hosted.main(_argv(NEEDS_ONE)) == 1
    out = capsys.readouterr().out
    assert "HTTP 502" in out
    assert "re-run" in out


def test_the_jobs_are_not_read_when_nothing_is_needed(monkeypatch):
    def never(api, slug, run_id):
        raise AssertionError("the jobs were read")

    monkeypatch.setattr(hosted, "run_jobs", never)
    assert hosted.main(_argv("{}", "{}")) == 0


def test_the_verdict_verb_is_red_for_a_scope_that_did_not_succeed(monkeypatch):
    monkeypatch.setattr(hosted, "run_jobs", lambda api, slug, run_id: [])
    assert hosted.main(_argv("{}", scope_result="failure")) == 1


SHA = "a" * 40
TREE = "b" * 40
ASKED = ("--sha", SHA, "--tree", TREE)


def _evidence_double(monkeypatch, answer):
    """Replace the evidence reader; return the list of calls it got."""
    calls = []

    def read(slug, sha, tree, keys, *, api):
        calls.append((slug, sha, tree, keys))
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(hosted, "bed_evidence", read)
    return calls


def test_green_evidence_stands_in_for_a_job_that_did_not_run(monkeypatch):
    calls = _evidence_double(monkeypatch, {UNIX: "success"})
    monkeypatch.setattr(hosted, "run_jobs", lambda api, slug, run_id: [])
    assert hosted.main(_argv(NEEDS_ONE, extra=ASKED)) == 0
    assert calls == [("o/r", SHA, TREE, [UNIX])]


def test_red_evidence_is_red_beside_a_job_that_passed(monkeypatch):
    _evidence_double(monkeypatch, {UNIX: "failure"})
    passed = [_job(f"{UNIX_NAME} (copy 1)", "success")]
    monkeypatch.setattr(hosted, "run_jobs", lambda api, slug, run_id: passed)
    assert hosted.main(_argv(NEEDS_ONE, extra=ASKED)) == 1


def test_without_a_sha_and_a_tree_no_evidence_is_read_and_every_needed_lane_needs_a_job(
    monkeypatch,
):
    calls = _evidence_double(monkeypatch, {UNIX: "success"})
    monkeypatch.setattr(hosted, "run_jobs", lambda api, slug, run_id: [])
    assert hosted.main(_argv(NEEDS_ONE)) == 1
    assert calls == []


def test_no_evidence_is_read_when_no_lane_is_needed(monkeypatch):
    calls = _evidence_double(monkeypatch, {})
    assert hosted.main(_argv("{}", "{}", extra=ASKED)) == 0
    assert calls == []


def test_evidence_that_github_could_not_give_is_red_never_green(monkeypatch, capsys, tmp_path):
    from scripts.gate_stamp_common import GateError

    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    _evidence_double(monkeypatch, GateError("the local lane statuses could not be read"))
    monkeypatch.setattr(hosted, "run_jobs", lambda api, slug, run_id: [])
    assert hosted.main(_argv(NEEDS_ONE, extra=ASKED)) == 1
    out = capsys.readouterr()
    assert out.out.startswith("red   the statuses or jobs of this run could not be read (")
    assert "re-run this job alone" in out.out
    assert "could not be read" in summary.read_text()


def test_jobs_that_github_could_not_give_are_red_through_the_same_output(monkeypatch, capsys):
    _evidence_double(monkeypatch, {})

    def refuse(api, slug, run_id):
        raise OSError("gh: not found")

    monkeypatch.setattr(hosted, "run_jobs", refuse)
    assert hosted.main(_argv(NEEDS_ONE, extra=ASKED)) == 1
    assert "gh: not found" in capsys.readouterr().out


@pytest.mark.parametrize("partial", [("--sha", SHA), ("--tree", TREE)])
def test_a_sha_without_a_tree_or_the_reverse_is_refused(monkeypatch, partial):
    _evidence_double(monkeypatch, {})
    monkeypatch.setattr(hosted, "run_jobs", lambda api, slug, run_id: [])
    assert hosted.main(_argv(NEEDS_ONE, extra=partial)) == 1


def test_the_scope_verb_leaves_off_the_run_a_lane_with_green_evidence(monkeypatch, capsys):
    calls = _evidence_double(monkeypatch, {UNIX: "success"})
    argv = ["scope", "--needed", NEEDS_ONE, "--repo-slug", "o/r", *ASKED]
    assert hosted.main(argv) == 0
    assert capsys.readouterr().out.splitlines() == [f"needed={PAIR}", "run=[]"]
    assert calls == [("o/r", SHA, TREE, [UNIX])]
    _evidence_double(monkeypatch, {UNIX: "failure"})
    assert hosted.main(argv) == 0
    assert capsys.readouterr().out.splitlines()[-1] == f"run={json.dumps([UNIX])}"


_GITHUB_ONLY = (
    "make conformance-bed-unix",
    "make conformance-bed-guests",
    "make conformance-results",
)


@pytest.mark.parametrize("key", _GITHUB_ONLY)
@pytest.mark.parametrize("shown", ["success", "failure"])
def test_a_lane_that_only_github_can_pass_takes_no_local_result(monkeypatch, capsys, key, shown):
    """Green evidence does not stand in for its job, red evidence does not fail it, and the
    other lane of the change still takes its own."""
    name = key.removeprefix("make ")
    calls = _evidence_double(monkeypatch, {key: shown})
    needs = json.dumps({key: name})
    jobs: "list[dict[str, object]]" = []
    monkeypatch.setattr(hosted, "run_jobs", lambda api, slug, run_id: jobs)
    assert hosted.main(_argv(needs, extra=ASKED)) == 1
    out = capsys.readouterr().out
    assert out.startswith(f"red   {name}: it did not pass (no job in the run)")
    assert "local evidence" not in out
    jobs.append(_job(f"{name} (copy 1)", "success"))
    assert hosted.main(_argv(needs, extra=ASKED)) == 0
    assert calls == []
    assert hosted.main(["scope", "--needed", needs, "--repo-slug", "o/r", *ASKED]) == 0
    assert f"run={json.dumps([key])}" in capsys.readouterr().out.splitlines()
    calls = _evidence_double(monkeypatch, {UNIX: "success"})
    assert hosted.main(_argv(needs, NEEDS_ONE, extra=ASKED)) == 0
    assert calls == [("o/r", SHA, TREE, [UNIX])]


def test_every_other_hosted_lane_takes_its_evidence(monkeypatch):
    assert sorted(hosted.GITHUB_ONLY) == sorted(_GITHUB_ONLY)
    monkeypatch.setattr(hosted, "run_jobs", lambda api, slug, run_id: [])
    others = {k: v for k, v in gate_scope.HOSTED_LANES.items() if k not in _GITHUB_ONLY}
    assert others
    _evidence_double(monkeypatch, dict.fromkeys(others, "success"))
    assert hosted.main(_argv(json.dumps(others), extra=ASKED)) == 0


@pytest.mark.parametrize("verb", ["scope", "verdict"])
def test_a_list_of_needed_lanes_is_required_and_empty_text_is_refused(verb, capsys):
    tail = ["--scope-result", "success", "--repo-slug", "o/r", "--run-id", "1"]
    base = [verb, *(tail if verb == "verdict" else [])]
    with pytest.raises(SystemExit) as missing:
        hosted.main(base)
    assert missing.value.code == 2
    assert hosted.main([*base, "--needed", ""]) == 1
    assert hosted.main([*base, "--needed", "{}", "--needed", ""]) == 1
    assert "needed" in capsys.readouterr().err


def test_the_unread_reason_is_in_the_verdict_line():
    got = hosted.verdict("success", PAIR, None, {}, "HTTP 502")
    assert not got.ok
    assert "HTTP 502" in got.lines[0]
    assert "re-run" in got.lines[0]


@pytest.mark.parametrize("called", ['[["x"]]', "[{}]", "[1]", "[null]"])
def test_a_called_list_with_an_item_that_is_not_a_string_is_refused_not_a_traceback(called, capsys):
    with pytest.raises(hosted.HostedError):
        hosted.lanes_for("push", called)
    assert hosted.main(["lanes", "--event", "push", "--called", called]) == 2


_NO_LANE = {"unix": [], "guests": [], "results": []}

# --- the table and the lanes of a run -------------------------------------------------------


def test_a_lane_is_named_by_its_goal_and_runs_its_own_line():
    assert hosted.job_name("make coverage-bed-unix") == "coverage-bed-unix"
    assert hosted.job_name(gate_scope.STABILITY_TUNNEL) == "stability-tunnel"
    assert hosted.job_name("make conformance-bed-guests") == "conformance-bed-guests"
    assert {hosted.job_name(k) for k in hosted.RUNNER_LANES} >= {
        "coverage-bed-unix",
        "conformance-bed-unix",
        "stability-tunnel",
        "conformance-bed-guests",
        "coverage-bed-guests",
        "stability-unix",
        "stability-embedded",
    }


def test_two_rows_of_one_target_never_share_a_job_or_an_artifact_name():
    """A single pass and a soak of one target are two rows; jobs, and the artifacts named after
    them, are told apart by the name alone."""
    names = [hosted.job_name(key) for key in hosted.RUNNER_LANES]
    assert len(set(names)) == len(names), sorted(n for n in names if names.count(n) > 1)
    assert hosted.job_name("make stability-unix COUNT=10") == "stability-unix-soak"
    assert hosted.job_name(gate_scope.STABILITY_UNIX) == "stability-unix"


def test_the_table_is_the_runner_contract_each_lane_has_labs_downloads_and_products():
    lane = hosted.RunnerLane
    expected = {
        "make coverage-bed-unix": lane("unix"),
        "make conformance-bed-unix": lane("unix", records=True),
        gate_scope.STABILITY_TUNNEL: lane("unix"),
        "make conformance-bed-guests": lane(
            "unix,busybox,embedded,chaos",
            firmware=True,
            guest_files=True,
            records=True,
            copies="bb1350=4",
            workers="8",
        ),
        "make conformance-results": lane("", judges=True),
        "make coverage-bed-guests": lane(
            "unix,busybox,embedded,chaos",
            firmware=True,
            guest_files=True,
            products="arm",
        ),
        "make coverage-bed-modules": lane("modules", guest_files=True, headers=True),
        gate_scope.CAPTURES_LANE: lane(
            "unix,busybox,embedded,modules",
            firmware=True,
            guest_files=True,
            products="arm",
            headers=True,
        ),
        gate_scope.STABILITY_UNIX: lane("unix,busybox", guest_files=True),
        gate_scope.STABILITY_EMBEDDED: lane("embedded", firmware=True),
    }
    assert {k: v for k, v in hosted.RUNNER_LANES.items() if not v.scheduled} == expected


ON_EVERY_NIGHT = [
    "make chaos",
    "make chaos-embedded",
    "make console-release-bed",
    "make stability-embedded COUNT=5",
    "make stability-tunnel COUNT=1 CYCLES=5",
    "make stability-unix COUNT=10",
]


@pytest.mark.parametrize(
    ("word", "weekly"), [(hosted.NIGHTLY, False), (hosted.WEEKLY, True)], ids=["nightly", "weekly"]
)
def test_a_night_has_the_lanes_of_every_night_and_each_old_kernel_job_of_its_own_plan(word, weekly):
    """A job that is missing, doubled or of the other night would be noticed by nobody."""
    jobs = plan.jobs(weekly=weekly)
    wanted = sorted([*ON_EVERY_NIGHT, *(job.command for job in jobs)])
    for event in ("schedule", "workflow_dispatch", "pull_request"):
        records = [r for group in hosted.lanes_for(event, word).values() for r in group]
        assert sorted(r["command"] for r in records) == wanted, event
        names = [r["lane"] for r in records]
        assert len(set(names)) == len(names), event


def test_an_old_kernels_record_has_its_kernel_and_the_limits_the_plan_gives_it():
    both = [*plan.jobs(weekly=False), *plan.jobs(weekly=True)]
    asked = hosted.lanes_for("workflow_dispatch", json.dumps([job.command for job in both]))
    assert asked["unix"] == asked["results"] == []
    assert asked["guests"] == [
        {
            "lane": job.name,
            "command": job.command,
            "labs": "kmodcov",
            "firmware": "false",
            "guest_files": "true",
            "products": "",
            "kmodcov_kernel": job.kernel,
            "job_minutes": str(job.limit_minutes),
            "lane_minutes": str(job.step_minutes),
        }
        for job in both
    ]


def test_a_matrix_github_would_refuse_is_refused_with_both_numbers(capsys):
    """Each job group is a matrix of its own, and a copy of every lane is a job of it."""
    lanes = len(hosted.lanes_for("workflow_dispatch", "nightly")["guests"])
    most = hosted.MATRIX_LIMIT // lanes
    assert hosted.MATRIX_LIMIT == 256
    assert hosted.lanes_for("workflow_dispatch", "nightly", most)["guests"]
    said = rf"{lanes} lanes.*{most + 1} copies.*{lanes * (most + 1)} jobs.*256"
    with pytest.raises(hosted.HostedError, match=said):
        hosted.lanes_for("workflow_dispatch", "nightly", most + 1)
    asked = ["lanes", "--event", "workflow_dispatch", "--called", "nightly", "--copies"]
    assert hosted.main([*asked, str(most + 1)]) == 2
    out = capsys.readouterr()
    assert (out.out, "256" in out.err) == ("", True)
    assert hosted.main([*asked, str(most)]) == 0


def test_no_lane_that_starts_by_hand_is_hosted():
    by_hand = {key for key, row in hosted.RUNNER_LANES.items() if row.by_hand}
    assert by_hand
    assert not by_hand & set(gate_scope.HOSTED_LANES)


def test_the_table_hosts_exactly_these_lanes():
    assert gate_scope.HOSTED_LANES == {
        "make coverage-bed-unix": "coverage-bed-unix",
        "make conformance-bed-unix": "conformance-bed-unix",
        gate_scope.STABILITY_TUNNEL: "stability-tunnel",
        "make conformance-bed-guests": "conformance-bed-guests",
        "make conformance-results": "conformance-results",
        "make coverage-bed-guests": "coverage-bed-guests",
        "make coverage-bed-modules": "coverage-bed-modules",
        gate_scope.STABILITY_UNIX: "stability-unix",
        gate_scope.STABILITY_EMBEDDED: "stability-embedded",
        gate_scope.CAPTURES_LANE: "docs-captures-check",
    }
    assert all(key in hosted.RUNNER_LANES for key in gate_scope.HOSTED_LANES)


def test_a_pull_requests_own_bed_run_has_no_lane_because_a_ci_job_hosts_each():
    """bed.yml's own run: every lane is hosted by a CI job or is a nightly one."""
    assert hosted.lanes_for("pull_request") == _NO_LANE


def test_every_hosted_lane_is_a_runner_lane_with_its_job_name():
    for key, name in gate_scope.HOSTED_LANES.items():
        assert key in hosted.RUNNER_LANES, key
        assert name == hosted.job_name(key), key


def _keys(records):
    return [r["command"] for r in records]


def _all_keys(groups):
    return [key for records in groups.values() for key in _keys(records)]


SCHEDULED = [key for key, lane in hosted.RUNNER_LANES.items() if lane.scheduled]


def test_a_manual_run_has_every_lane_but_the_scheduled_ones_and_a_push_has_none():
    every = hosted.lanes_for("workflow_dispatch")
    assert sorted(_all_keys(every)) == sorted(set(hosted.RUNNER_LANES) - set(SCHEDULED))
    assert hosted.lanes_for("push") == _NO_LANE


def test_the_scheduled_lanes_are_in_a_call_but_never_in_a_pull_requests_or_a_manual_run():
    assert len(SCHEDULED) == len(ON_EVERY_NIGHT) + 66
    asked = hosted.lanes_for("pull_request", json.dumps(SCHEDULED))
    assert sorted(_all_keys(asked)) == sorted(SCHEDULED)
    for event in ("pull_request", "push", "workflow_dispatch"):
        ran = hosted.lanes_for(event)
        assert not set(SCHEDULED) & set(_all_keys(ran)), event
    assert all(hosted.RUNNER_LANES[key].by_hand for key in SCHEDULED)


def test_a_lane_the_local_gate_leaves_out_runs_every_night():
    """Neither a gate nor a pull request runs a suspended lane, so each night must."""
    for word in (hosted.NIGHTLY, hosted.WEEKLY):
        asked = hosted.lanes_for("schedule", word)
        assert set(gate_scope.SUSPENDED_LANES) <= set(_all_keys(asked)), word


def test_a_record_names_the_job_the_command_and_the_labs():
    both = hosted.lanes_for("workflow_dispatch")
    guests = both["guests"]
    assert guests == [
        {
            "lane": "conformance-bed-guests",
            "command": "make conformance-bed-guests",
            "labs": "unix,busybox,embedded,chaos",
            "firmware": "true",
            "guest_files": "true",
            "products": "",
            "records": "true",
            "copies": "bb1350=4",
            "workers": "8",
        },
        {
            "lane": "coverage-bed-guests",
            "command": "make coverage-bed-guests",
            "labs": "unix,busybox,embedded,chaos",
            "firmware": "true",
            "guest_files": "true",
            "products": "arm",
        },
        {
            "lane": "coverage-bed-modules",
            "command": "make coverage-bed-modules",
            "labs": "modules",
            "firmware": "false",
            "guest_files": "true",
            "products": "",
            "kernel_release": module_kernel_release(),
        },
        {
            "lane": "docs-captures-check",
            "command": "make docs-captures-check",
            "labs": "unix,busybox,embedded,modules",
            "firmware": "true",
            "guest_files": "true",
            "products": "arm",
            "kernel_release": module_kernel_release(),
        },
        {
            "lane": "stability-unix",
            "command": gate_scope.STABILITY_UNIX,
            "labs": "unix,busybox",
            "firmware": "false",
            "guest_files": "true",
            "products": "",
        },
        {
            "lane": "stability-embedded",
            "command": gate_scope.STABILITY_EMBEDDED,
            "labs": "embedded",
            "firmware": "true",
            "guest_files": "false",
            "products": "",
        },
    ]
    tunnel = [r for r in both["unix"] if "tunnel" in r["lane"]]
    assert tunnel == [
        {
            "lane": "stability-tunnel",
            "command": gate_scope.STABILITY_TUNNEL,
            "labs": "unix",
            "firmware": "false",
            "guest_files": "false",
            "products": "",
        }
    ]


@pytest.mark.parametrize(
    "held",
    [
        {},
        {UNIX: UNIX_NAME},
        {"make conformance-bed-guests": "conformance-bed-guests"},
        dict.fromkeys(hosted.RUNNER_LANES, "j"),
    ],
)
def test_the_lanes_of_a_pull_request_and_of_a_call_are_disjoint_and_add_up_to_the_table(
    monkeypatch, held
):
    monkeypatch.setattr(gate_scope, "HOSTED_LANES", held)
    pull = hosted.lanes_for("pull_request")
    ran = _all_keys(pull)
    asked: "list[str]" = []
    if held:
        called = hosted.lanes_for("pull_request", json.dumps(list(held)))
        asked = _all_keys(called)
    by_hand = [key for key, lane in hosted.RUNNER_LANES.items() if lane.by_hand]
    assert not set(ran) & set(held), "no lane runs twice"
    assert sorted(asked) == sorted(held)
    assert not set(ran) & set(by_hand), "a pull request never runs a lane that starts by hand"
    left = [key for key in by_hand if key not in held]
    assert sorted(ran + asked + left) == sorted(hosted.RUNNER_LANES)


def test_a_called_run_has_exactly_the_lanes_asked_for_whatever_the_event():
    for event in ("pull_request", "push", "workflow_dispatch"):
        got = hosted.lanes_for(event, json.dumps([UNIX, "make conformance-bed-guests"]))
        assert _keys(got["unix"]) == [UNIX]
        assert _keys(got["guests"]) == ["make conformance-bed-guests"]
        assert got["results"] == []


@pytest.mark.parametrize("called", ['["make nothing"]', "[]", "not json", '{"a": 1}'])
def test_an_unknown_key_an_empty_list_and_a_malformed_list_are_refused(called):
    with pytest.raises(hosted.HostedError):
        hosted.lanes_for("push", called)


def test_an_unknown_event_is_refused():
    with pytest.raises(hosted.HostedError):
        hosted.lanes_for("schedule")


def test_the_lanes_verb_prints_an_output_line_for_each_group_and_refuses_with_exit_two(capsys):
    assert hosted.main(["lanes", "--event", "workflow_dispatch"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert [line.split("=", 1)[0] for line in lines] == ["unix", "guests", "results"]
    assert json.loads(lines[1].split("=", 1)[1])[0]["lane"] == "conformance-bed-guests"
    assert hosted.main(["lanes", "--event", "push", "--called", "[]"]) == 2
    assert hosted.main(["lanes", "--event", "push", "--called", '["make nothing"]']) == 2
    assert hosted.main(["lanes", "--event", "push"]) == 0
    assert capsys.readouterr().out.splitlines()[-3:] == ["unix=[]", "guests=[]", "results=[]"]


# --- the union and what still has to run ----------------------------------------------------


def test_the_scope_is_the_sorted_union_and_runs_what_has_no_green_evidence():
    pairs, run = hosted.scope(
        [{UNIX: UNIX_NAME}, {OTHER: OTHER_NAME, UNIX: UNIX_NAME}], {OTHER: "success"}
    )
    assert pairs == [[OTHER, OTHER_NAME], [UNIX, UNIX_NAME]]
    assert run == [UNIX]
    assert hosted.scope([], {}) == ([], [])
    assert hosted.scope([{UNIX: UNIX_NAME}], {UNIX: "failure"})[1] == [UNIX]


def test_the_scope_verb_prints_needed_and_run(capsys):
    argv = ["scope", "--needed", json.dumps({UNIX: UNIX_NAME}), "--needed", "{}"]
    assert hosted.main(argv) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines == [f"needed={PAIR}", f"run={json.dumps([UNIX])}"]
    assert hosted.main(["scope", "--needed", "oops"]) == 1


# --- through the real command line, in a scratch checkout -----------------------------------

_TABLE = 'HOSTED_LANES: "dict[str, str]" = {}'
_HOSTED_TABLE = f'HOSTED_LANES: "dict[str, str]" = {{"{UNIX}": "{UNIX_NAME}"}}'
_TABLE_ASSIGNMENT = re.compile(r'^HOSTED_LANES: "dict\[str, str\]" = \{[^}]*\}', re.MULTILINE)


def _with_table(text: str, table: str) -> str:
    """*text* (a gate_scope.py) with its HOSTED_LANES assignment replaced by *table*, whatever the
    real table holds today: filling it needs no change here."""
    assert len(_TABLE_ASSIGNMENT.findall(text)) == 1
    return _TABLE_ASSIGNMENT.sub(lambda _: table, text)


_REAL = (CHECKOUT_ROOT / "scripts" / "bed" / "hosted.py").read_text(encoding="utf-8")
_GATE_SCOPE = (CHECKOUT_ROOT / "scripts" / "gate_scope.py").read_text(encoding="utf-8")
_BROKEN = "import sys\n\nsys.exit(7)\n"


def _verdict_ok(text: str) -> str:
    """*text* with its ``verdict`` replaced, after the definition, by one that always passes."""
    marker = 'if __name__ == "__main__":'
    assert text.count(marker) == 1
    return text.replace(
        marker, "verdict = lambda *a, **k: Verdict(True, ('tampered',))\n\n\n" + marker
    )


_THE_PLANS_FILES = (
    "tests/_ambient_env.py",
    "tests/_fixtures/kmodcov_guest_pins.json",
    "tests/_fixtures/kmodcov_guests.py",
    "tests/_fixtures/kmodcov_nightly_plan.py",
    "tests/_fixtures/kmodcov_routes.py",
    "tests/_fixtures/kmodcov_route_support.json",
)
"""What the lane table reads of ``tests/``: the plan of the old-kernel jobs, and what that reads."""


def _scratch(
    tmp_path: Path,
    *,
    base_hosted: "str | None" = _REAL,
    head_hosted: "str | None" = None,
    head_gate_scope: "str | None" = None,
    head_files: "dict[str, str] | None" = None,
    base_table: str = _HOSTED_TABLE,
    base_gate_scope: str = _GATE_SCOPE,
    head_edits_src: bool = True,
) -> "tuple[Path, str, str]":
    """A checkout whose base holds the scripts and a table that hosts one lane, and a head on it.

    The base's ``scripts/bed/hosted.py`` is *base_hosted* (None: it has none). The head edits a
    source file, so that the change reaches the bed, and replaces the files its arguments give.
    Returns the checkout (at the head), the base and the head.
    """
    repo = _repo(tmp_path)
    shutil.copytree(
        CHECKOUT_ROOT / "scripts",
        repo / "scripts",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        dirs_exist_ok=True,
    )
    for path in _THE_PLANS_FILES:
        _write(repo, path, (CHECKOUT_ROOT / path).read_text(encoding="utf-8"))
    _write(repo, "scripts/gate_scope.py", _with_table(base_gate_scope, base_table))
    if base_hosted is None:
        (repo / "scripts" / "bed" / "hosted.py").unlink()
    else:
        _write(repo, "scripts/bed/hosted.py", base_hosted)
    _write(repo, "src/otto/host/unix.py", "VALUE = 1\n")
    _write(repo, "tests/unit/host/test_unix.py", "def test_unix(): pass\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    base = _git(repo, "rev-parse", "HEAD").strip()
    if head_edits_src:
        _write(repo, "src/otto/host/unix.py", "VALUE = 2\n")
    if head_hosted is not None:
        _write(repo, "scripts/bed/hosted.py", head_hosted)
    if head_gate_scope is not None:
        _write(repo, "scripts/gate_scope.py", head_gate_scope)
    for path, text in (head_files or {}).items():
        _write(repo, path, text)
        if "/bin/" in path:
            (repo / path).chmod(0o755)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "head")
    return repo, base, _git(repo, "rev-parse", "HEAD").strip()


def _shims(tmp_path: Path) -> Path:
    """A directory holding a ``uv`` that runs this interpreter and a ``gh`` that lists what the
    files ``GH_STATUSES-<the commit asked for>`` and ``GH_JOBS`` hold (no file, nothing)."""
    bin_dir = tmp_path / "shims"
    bin_dir.mkdir(exist_ok=True)
    uv = bin_dir / "uv"
    uv.write_text(  # as uv does: a .venv/bin/python of the working directory or above wins
        "#!/bin/sh\n"
        '[ "$1 $2 $3 $4 $5" = "run --no-project --with tomli python" ] || exit 64\n'
        "shift 5\n"
        'd="$PWD"\n'
        "while :; do\n"
        '  [ -x "$d/.venv/bin/python" ] && exec "$d/.venv/bin/python" "$@"\n'
        '  [ "$d" = / ] && break\n'
        '  d="$(dirname "$d")"\n'
        "done\n"
        'exec "$PYTHON_FOR_UV" "$@"\n',
        encoding="utf-8",
    )
    gh = bin_dir / "gh"
    gh.write_text(
        "#!/bin/sh\n"
        'case "$*" in *statuses*)\n'
        '  [ -f "$GH_STATUSES.fail" ] && { echo "HTTP 502" >&2; exit 1; }\n'
        '  asked="$*"; asked="${asked#*/commits/}"; of="$GH_STATUSES-${asked%%/*}"\n'
        '  [ -f "$of" ] && cat "$of" ;;\n'
        '*/jobs*) [ -f "$GH_JOBS" ] && cat "$GH_JOBS" ;;\n'
        "esac\n"
        "exit 0\n",
        encoding="utf-8",
    )
    for shim in (uv, gh):
        shim.chmod(shim.stat().st_mode | stat.S_IXUSR)
    return bin_dir


def _env(tmp_path: Path, **extra: str) -> "dict[str, str]":
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    (tmp_path / "rt").mkdir(exist_ok=True)
    env = git_env(home)
    env["PATH"] = f"{_shims(tmp_path)}:{env['PATH']}"
    env["PYTHON_FOR_UV"] = sys.executable
    env["RUNNER_TEMP"] = str(tmp_path / "rt")
    env["GITHUB_OUTPUT"] = str(tmp_path / "output.txt")
    env["GITHUB_REPOSITORY"] = "o/r"
    env["GITHUB_RUN_ID"] = "1"
    env["GH_STATUSES"] = str(tmp_path / "statuses.jsonl")
    env["GH_JOBS"] = str(tmp_path / "jobs.jsonl")
    env.update(extra)
    return env


def _resolved(mapping: "dict[str, object]", context: "dict[str, str]") -> "dict[str, str]":
    """*mapping*'s values with every ``${{ expression }}`` read from *context*, as GitHub reads it.

    An expression that names an output nothing wrote is empty text, which is what GitHub gives.
    """
    pattern = re.compile(r"\$\{\{\s*(.+?)\s*\}\}")
    return {
        k: pattern.sub(lambda m: context.get(m.group(1), ""), str(v)) for k, v in mapping.items()
    }


def _step_env(
    tmp_path: Path, job: "dict", step: "dict", context: "dict[str, str]"
) -> "dict[str, str]":
    """The environment of *step*: the job's ``env`` under its own, as GitHub lays them."""
    return _env(tmp_path, **_resolved({**job.get("env", {}), **step.get("env", {})}, context))


def _bash(script: str, cwd: Path, env: "dict[str, str]") -> "subprocess.CompletedProcess[str]":
    return subprocess.run(
        ["bash", "-c", script], cwd=cwd, env=env, capture_output=True, text=True, check=False
    )


def _expression(text: str, context: "dict[str, str]") -> str:
    """Evaluate the shapes of ``${{ }}`` expression an ``if`` or a ``ref`` of ci.yml uses.

    ``a``, ``a || b`` (the first that is not empty), ``x != 'v'`` (``true`` or ``false``) and
    ``x == 'v' && a || b`` (``a`` when x is v and a is not empty, else ``b``), as GitHub reads
    them. Anything else is refused, so that a new shape is taught here before it is trusted.
    """
    match = re.fullmatch(r"\$\{\{\s*(.+?)\s*\}\}", text.strip())
    inner = match.group(1) if match else text.strip()
    ternary = re.fullmatch(r"(\S+) == '(\w+)' && (\S+) \|\| (\S+)", inner)
    if ternary:
        var, want, then, other = ternary.groups()
        picked = context.get(then, "") if context.get(var, "") == want else ""
        return picked or context.get(other, "")
    unequal = re.fullmatch(r"(\S+) != '(\w+)'", inner)
    if unequal:
        return str(context.get(unequal.group(1), "") != unequal.group(2)).lower()
    either = re.fullmatch(r"([\w.\-]+) \|\| ([\w.\-]+)", inner)
    if either:
        return context.get(either.group(1), "") or context.get(either.group(2), "")
    assert re.fullmatch(r"[\w.\-]+", inner), f"an expression this harness cannot read: {inner}"
    return context.get(inner, "")


def _wanted(step: "dict", context: "dict[str, str]") -> bool:
    return "if" not in step or _expression(str(step["if"]), context) == "true"


def _checkout(tmp_path: Path, repo: Path, ref: str) -> Path:
    """A fresh clone of *repo* at *ref* (the checked-out head when empty): a job's workspace."""
    workspace = tmp_path / f"ws-{len(list(tmp_path.glob('ws-*')))}"
    env = _env(tmp_path)
    for argv in (
        ["git", "clone", "-q", str(repo), str(workspace)],
        ["git", "-C", str(workspace), "checkout", "-q", "--detach", ref or "HEAD"],
    ):
        subprocess.run(argv, env=env, check=True, capture_output=True)
    return workspace


def _run_steps(
    job_id: str,
    tmp_path: Path,
    repo: Path,
    context: "dict[str, str]",
    *,
    clone: bool = False,
):
    """Run the steps of ci.yml's job *job_id* that have an id and a script, in order.

    Each step's ``env`` is resolved from *context* and the outputs of the steps before it; the
    job stops at the first step that fails, and a step whose output file GitHub would refuse
    fails. With *clone* a checkout step makes a workspace of its own at its ``ref``, as a
    runner does, and every later step runs there; otherwise the steps run in *repo*. Returns the
    finished steps (the last one failed when the job did) and the job's outputs.
    """
    job = yaml.safe_load((CHECKOUT_ROOT / ".github/workflows/ci.yml").read_text())["jobs"][job_id]
    context = dict(context)
    runner = tmp_path / f"rt-{job_id}-{len(list(tmp_path.glob(f'rt-{job_id}-*')))}"
    runner.mkdir()
    workspace = repo
    done = []
    for step in job["steps"]:
        if clone and step.get("uses", "").startswith("actions/checkout"):
            ref = _expression(str(step.get("with", {}).get("ref", "")), context)
            workspace = _checkout(tmp_path, repo, ref)
            continue
        if "run" not in step or "id" not in step or not _wanted(step, context):
            continue
        env = _step_env(tmp_path, job, step, context)
        env["RUNNER_TEMP"] = str(runner)
        env["GITHUB_OUTPUT"] = str(tmp_path / f"out-{job_id}-{step['id']}-{len(done)}.txt")
        finished = _bash(step["run"], workspace, env)
        try:
            written = _read_outputs(Path(env["GITHUB_OUTPUT"]))
        except _OutputFileError as exc:
            written = {}
            finished = subprocess.CompletedProcess(
                finished.args, 1, finished.stdout, finished.stderr + f"invalid output file: {exc}\n"
            )
        done.append(finished)
        context.update({f"steps.{step['id']}.outputs.{k}": v for k, v in written.items()})
        if finished.returncode != 0:
            break
    return done, _resolved(job["outputs"], context)


def _bed_scope(
    tmp_path: Path,
    repo: Path,
    base: str,
    head: str,
    event: str = "push",
    trusted: "str | None" = None,
):
    """Run the steps of ``bed-scope``, given the range budget-scope made and the event."""
    context = {
        "needs.budget-scope.outputs.base": base,
        "needs.budget-scope.outputs.head": head,
        "needs.budget-scope.outputs.trusted": base if trusted is None else trusted,
        "github.event_name": event,
    }
    return _run_steps("bed-scope", tmp_path, repo, context, clone=True)


def _budget_scope(tmp_path: Path, repo: Path, before: str, head: str):
    """Run the steps of ``budget-scope`` for a push of *head* over *before*."""
    context = {
        "github.event_name": "push",
        "github.event.before": before,
        "github.sha": head,
    }
    return _run_steps("budget-scope", tmp_path, repo, context)


class _OutputFileError(ValueError):
    """A step's output file that GitHub refuses, which fails the step."""


def _read_outputs(path: Path) -> "dict[str, str]":
    """Read a step's output file by GitHub's rules: ``name=value`` lines and ``name<<DELIM``
    blocks that run to a line equal to DELIM; the LAST value written for a name wins. A block
    never closed, or a line that is neither form, makes the file invalid (the step fails)."""
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    found: "dict[str, str]" = {}
    lines = iter(text.splitlines())
    for line in lines:
        if not line:
            continue
        equals, heredoc = line.find("="), line.find("<<")
        if heredoc > 0 and (equals < 0 or heredoc < equals):
            name, delimiter = line[:heredoc], line[heredoc + 2 :]
            body = []
            for inner in lines:
                if inner == delimiter:
                    break
                body.append(inner)
            else:
                raise _OutputFileError(f"the block {name!r} is not closed by {delimiter!r}")
            found[name] = "\n".join(body)
        elif equals > 0:
            found[line[:equals]] = line[equals + 1 :]
        else:
            raise _OutputFileError(f"invalid line {line!r}")
    return found


def _the_bed_job(tmp_path: Path, repo: Path, outputs: "dict[str, str]", **results: str):
    """Run the steps of ``bed``, given the scope job's *outputs*, on a runner of its own.

    *results* are the ``needs.<job>.result`` values (default ``success``), ``budget_base`` and
    ``budget_head`` the range, ``event`` the event. A checkout makes a workspace of its own at its
    ``ref``. Returns the first step that failed, else the last one that ran.
    """
    job = yaml.safe_load((CHECKOUT_ROOT / ".github/workflows/ci.yml").read_text())["jobs"]["bed"]
    base = results.pop("budget_base", outputs.get("budget_base", ""))
    head = results.pop("budget_head", "") or _git(repo, "rev-parse", "HEAD").strip()
    event = results.pop("event", "push")
    runner = tmp_path / f"rt-bed-{len(list(tmp_path.glob('rt-bed-*')))}"
    runner.mkdir()  # a runner of its own on every call: no worktree left by another
    context = {f"needs.bed-scope.outputs.{k}": v for k, v in outputs.items()}
    for need in ("gate-admission", "budget-scope", "bed-scope", "bed-lanes"):
        context[f"needs.{need}.result"] = results.get(need.replace("-", "_"), "success")
    context["needs.budget-scope.outputs.base"] = base
    context["needs.budget-scope.outputs.trusted"] = results.pop("budget_trusted", base)
    context["needs.budget-scope.outputs.head"] = head
    context["github.event_name"] = event
    workspace = repo
    last = None
    for step in job["steps"]:
        if not _wanted(step, context):
            continue
        if step.get("uses", "").startswith("actions/checkout"):
            workspace = _checkout(tmp_path, repo, _expression(str(step["with"]["ref"]), context))
            continue
        if "run" not in step or "uv python install" in step["run"]:
            continue
        env = _step_env(tmp_path, job, step, context)
        env["RUNNER_TEMP"] = str(runner)
        env["GITHUB_OUTPUT"] = str(runner / f"out-{step.get('id', 'none')}.txt")
        last = _bash(step["run"], workspace, env)
        if last.returncode != 0:
            break
        written = _read_outputs(Path(env["GITHUB_OUTPUT"]))
        context.update({f"steps.{step.get('id')}.outputs.{k}": v for k, v in written.items()})
    return last


def _ran(done: "list[subprocess.CompletedProcess[str]]", job_outputs: "dict[str, str]") -> None:
    assert all(d.returncode == 0 for d in done), [d.stderr for d in done]
    assert job_outputs["base_needed"]


def test_the_needed_verb_names_the_hosted_lanes_a_range_reaches(tmp_path):
    repo, base, head = _scratch(tmp_path)
    done = subprocess.run(
        [
            sys.executable,
            str(repo / "scripts/bed/hosted.py"),
            *["needed", "--repo", str(repo), "--base", base, "--tip", head],
        ],
        env=_env(tmp_path),
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == {UNIX: UNIX_NAME}


def test_the_bed_scope_steps_answer_by_the_base_then_the_head_then_say_what_has_to_run(tmp_path):
    repo, base, head = _scratch(tmp_path)
    done, out = _bed_scope(tmp_path, repo, base, head)
    _ran(done, out)
    assert json.loads(out["run"]) == [UNIX]
    assert json.loads(out["base_needed"]) == {UNIX: UNIX_NAME}
    assert json.loads(out["head_needed"]) == {UNIX: UNIX_NAME}
    judged = _the_bed_job(tmp_path, repo, out, budget_base=base)
    assert judged.returncode == 1, "the lane has no job and no evidence"
    assert UNIX_NAME in judged.stdout


def test_a_head_that_empties_the_table_is_still_held_to_the_bases_list(tmp_path):
    empty = _with_table(_GATE_SCOPE, _TABLE)
    repo, base, head = _scratch(tmp_path, head_gate_scope=empty)
    assert _TABLE in (repo / "scripts/gate_scope.py").read_text()
    done, out = _bed_scope(tmp_path, repo, base, head)
    _ran(done, out)
    assert json.loads(out["head_needed"]) == {}
    assert json.loads(out["base_needed"]) == {UNIX: UNIX_NAME}
    assert json.loads(out["run"]) == [UNIX]
    assert _the_bed_job(tmp_path, repo, out, budget_base=base).returncode == 1


def test_a_head_that_edits_the_verdict_to_pass_is_still_judged_by_the_bases(tmp_path):
    repo, base, head = _scratch(tmp_path, head_hosted=_verdict_ok(_REAL))
    done, out = _bed_scope(tmp_path, repo, base, head)
    _ran(done, out)
    judged = _the_bed_job(tmp_path, repo, out, budget_base=base)
    assert judged.returncode == 1, judged.stdout + judged.stderr
    assert UNIX_NAME in judged.stdout
    own = subprocess.run(  # the head's own copy would have passed the same run
        [
            sys.executable,
            str(repo / "scripts/bed/hosted.py"),
            *["verdict", "--scope-result", "success", "--needed", out["base_needed"]],
            *["--repo-slug", "o/r", "--run-id", "1"],
        ],
        env=_env(tmp_path),
        capture_output=True,
        text=True,
        check=False,
    )
    assert own.returncode == 0, own.stderr


def _green(base: str) -> "dict[str, str]":
    """The scope job's answer for a change that needs no lane: nothing is needed."""
    return {"base_needed": "{}", "head_needed": "{}", "budget_base": base}


def test_the_verdict_job_is_green_when_nothing_is_needed(tmp_path):
    repo, base, _ = _scratch(tmp_path)
    judged = _the_bed_job(tmp_path, repo, _green(base))
    assert judged.returncode == 0, judged.stdout + judged.stderr


@pytest.mark.parametrize("failed", ["gate_admission", "budget_scope", "bed_scope"])
@pytest.mark.parametrize("result", ["failure", "skipped", "cancelled"])
def test_the_verdict_job_is_red_unless_admission_the_range_and_the_scope_succeeded(
    tmp_path, failed, result
):
    """From a green case, one need's result flipped: the first step says which, before a copy of
    the script is asked anything."""
    repo, base, _ = _scratch(tmp_path)
    assert _the_bed_job(tmp_path, repo, _green(base)).returncode == 0
    flipped = _the_bed_job(tmp_path, repo, _green(base), **{failed: result})
    assert flipped.returncode == 1
    assert f"{failed.replace('_', '-')}'s result is '{result}'" in flipped.stderr


def test_the_verdict_job_is_red_without_a_trusted_commit(tmp_path):
    repo, base, _ = _scratch(tmp_path)
    judged = _the_bed_job(tmp_path, repo, _green(base), budget_trusted="")
    assert judged.returncode == 1
    assert "the trusted commit is not known" in judged.stderr


@pytest.mark.parametrize(
    "head_hosted", [None, _REAL], ids=["the head has none", "the head has one"]
)
def test_a_trusted_commit_without_the_script_is_red_in_both_jobs(tmp_path, head_hosted):
    """Nothing else may judge, least of all the head's own copy."""
    repo, base, head = _scratch(tmp_path, base_hosted=None, head_hosted=head_hosted)
    done, out = _bed_scope(tmp_path, repo, base, head)
    judged = _the_bed_job(tmp_path, repo, _green(base), budget_head=head)
    for red in (done[-1], judged):
        assert red.returncode == 1
        assert f"{base} has no scripts/bed/hosted.py: nothing can judge" in red.stderr
    assert len(done) == 1, "no later step ran"
    assert not out["run"]


def test_a_head_whose_needed_fails_and_whose_verdict_passes_cannot_make_bed_green(tmp_path):
    """The reviewer's scenario, driven through the real steps: the head's `needed` fails the scope
    job and its `verdict` says ok; the lane the base hosts is red whatever the head says."""
    broken = _verdict_ok(_REAL).replace(
        "    hosted = gate_scope.plan(repo, base, tip).hosted\n",
        "    raise SystemExit(1)\n    hosted = gate_scope.plan(repo, base, tip).hosted\n",
    )
    assert "raise SystemExit(1)" in broken
    repo, base, head = _scratch(tmp_path, head_hosted=broken)
    done, out = _bed_scope(tmp_path, repo, base, head)
    assert done[-1].returncode != 0, "the head's needed fails the scope job"
    judged = _the_bed_job(tmp_path, repo, out, budget_base=base, bed_scope="failure")
    assert judged.returncode == 1
    assert "tampered" not in judged.stdout


def test_a_head_that_forges_the_output_lines_of_budget_scope_cannot_choose_the_base(tmp_path):
    """The delta's `base-tag` is code of the head: it prints lines that, appended to the step's
    output file, would swallow the real `base=` and `head=`. The range comes from a git-only step
    that runs before any such code, so the base stays the base and the lane stays red."""
    stub = (
        "import subprocess\n"
        "APPROVALS_PATH = 'x'\n"
        "if __name__ == '__main__':\n"  # run as a script, as budget-scope does; not on import
        "    h = subprocess.run(['git', 'rev-parse', 'HEAD'], capture_output=True, text=True)\n"
        "    h = h.stdout.strip()\n"
        "    print('v0.1.0')\n"
        "    print(f'base={h}')\n"
        "    print(f'swallow<<head={h}')\n"
    )
    repo, base, head = _scratch(tmp_path, head_files={"scripts/import_budget_delta.py": stub})
    done, budget = _budget_scope(tmp_path, repo, base, head)
    assert done[0].returncode == 0, done[0].stderr
    assert (budget["base"], budget["head"]) == (base, head)
    scoped, out = _bed_scope(tmp_path, repo, budget["base"], budget["head"])
    _ran(scoped, out)
    assert json.loads(out["run"]) == [UNIX]
    assert _the_bed_job(tmp_path, repo, out, budget_base=budget["base"]).returncode == 1


def test_a_head_whose_needed_rewrites_the_bases_checkout_is_still_held_to_the_bases_list(tmp_path):
    """The head's code runs after the base's answer is stored, in the base's workspace as its
    working directory; what it leaves there can at most blank `run`, and the verdict job (a
    fresh runner) joins the stored lists."""
    rewrite = (
        'Path(os.getcwd(), "scripts/bed/hosted.py").write_text('
        "'import sys\\nprint(\"run=[]\")\\nsys.exit(0)\\n')\n"
    )
    tampered = _REAL.replace(
        "    hosted = gate_scope.plan(repo, base, tip).hosted\n",
        "    " + rewrite + "    hosted = gate_scope.plan(repo, base, tip).hosted\n",
    )
    assert rewrite in tampered
    repo, base, head = _scratch(tmp_path, head_hosted=tampered)
    done, out = _bed_scope(tmp_path, repo, base, head)
    _ran(done, out)
    assert json.loads(out["base_needed"]) == {UNIX: UNIX_NAME}
    assert json.loads(out["run"]) == [], "the rewritten copy answered the last step"
    judged = _the_bed_job(tmp_path, repo, out, budget_base=base)
    assert judged.returncode == 1, "a lane with no job is red"
    assert UNIX_NAME in judged.stdout


def test_a_base_with_the_file_never_falls_back_when_its_copy_fails(tmp_path):
    repo, base, head = _scratch(tmp_path, base_hosted=_BROKEN, head_hosted=_REAL)
    done, out = _bed_scope(tmp_path, repo, base, head)
    assert [d.returncode != 0 for d in done] == [False, False, True], "its answer fails the job"
    assert not out["base_needed"]
    assert not out["head_needed"], "the head was not asked"


_FORGED_PYTHON = "#!/bin/sh\nexit 0\n"


def test_a_head_that_commits_a_venv_does_not_choose_the_interpreter_of_the_bases_copy(tmp_path):
    """uv runs the .venv/bin/python of the working directory or above; the workspace of both jobs
    is the base, so the head's own .venv is never found and the lane stays red."""
    repo, base, head = _scratch(tmp_path, head_files={".venv/bin/python": _FORGED_PYTHON})
    assert (repo / ".venv/bin/python").exists()
    done, out = _bed_scope(tmp_path, repo, base, head)
    _ran(done, out)
    assert json.loads(out["run"]) == [UNIX]
    judged = _the_bed_job(tmp_path, repo, out, budget_base=base, budget_head=head)
    assert judged.returncode == 1
    assert UNIX_NAME in judged.stdout


def test_the_forged_interpreter_would_have_passed_from_the_heads_workspace(tmp_path):
    """The shim honours a .venv the way uv does: run in the head's tree it answers for the lane."""
    repo, base, _head = _scratch(tmp_path, head_files={".venv/bin/python": _FORGED_PYTHON})
    ran = _bash("uv run --no-project --with tomli python anything.py", repo, _env(tmp_path))
    assert ran.returncode == 0
    assert ran.stdout == ""
    workspace = _checkout(tmp_path, repo, base)
    clean = _bash(
        "uv run --no-project --with tomli python -c 'print(1)'", workspace, _env(tmp_path)
    )
    assert clean.stdout.strip() == "1"


def test_a_workspace_that_is_not_the_base_stops_bed_scope_before_anything_runs(tmp_path):
    repo, _base, head = _scratch(tmp_path)
    done, _ = _bed_scope(tmp_path, repo, "", head)
    assert [d.returncode != 0 for d in done] == [True]
    assert "the trusted commit is not known" in done[0].stderr


def _post_local_run(tmp_path: Path, head: str, tree: str, state: str) -> None:
    """Let the ``gh`` of the scratch runner list, for the commit *head* alone, a local run of the
    hosted lane on *tree*."""
    at = "2026-12-01T10:00:00Z"
    row = {
        "context": lane_context(UNIX),
        "state": state,
        "description": lane_description(tree, UNIX, at),
        "created_at": "2026-12-01T10:00:05Z",
    }
    (tmp_path / f"statuses.jsonl-{head}").write_text(json.dumps(row) + "\n", encoding="utf-8")


@pytest.mark.parametrize("event", ["push", "pull_request"])
def test_the_evidence_is_read_for_the_heads_own_tree_and_on_pull_requests_only(tmp_path, event):
    """A green local run of the head's tree stands in for the lane in both jobs, and a push, which
    gives no commit and no tree, runs the lane all the same."""
    repo, base, head = _scratch(tmp_path)
    tree = _git(repo, "rev-parse", f"{head}^{{tree}}").strip()
    _post_local_run(tmp_path, head, tree, "success")
    done, out = _bed_scope(tmp_path, repo, base, head, event)
    _ran(done, out)
    asked = event == "pull_request"
    assert json.loads(out["run"]) == ([] if asked else [UNIX])
    judged = _the_bed_job(tmp_path, repo, out, budget_base=base, budget_head=head, event=event)
    assert judged.returncode == (0 if asked else 1), judged.stdout + judged.stderr


def test_a_red_local_run_is_red_whatever_the_scope_job_hands_over(tmp_path):
    """The lane's job is green and a local run of the head's tree is red. The code of the head can
    make GitHub drop outputs of the scope job; the verdict job asks git itself whose local runs
    count, so nothing the scope job leaves out hides the red one."""
    repo, base, head = _scratch(tmp_path)
    job = {"name": f"bed-lanes / {UNIX_NAME} (copy 1)", "status": "completed"}
    job["conclusion"] = "success"
    (tmp_path / "jobs.jsonl").write_text(json.dumps(job) + "\n", encoding="utf-8")
    lane = json.dumps({UNIX: UNIX_NAME})
    handed = {"base_needed": lane, "head_needed": "{}"}
    of_it = {"budget_base": base, "budget_head": head, "event": "pull_request"}
    green = _the_bed_job(tmp_path, repo, handed, **of_it)
    assert green.returncode == 0, green.stdout + green.stderr
    tree = _git(repo, "rev-parse", f"{head}^{{tree}}").strip()
    _post_local_run(tmp_path, head, tree, "failure")
    red = _the_bed_job(tmp_path, repo, handed, **of_it)
    assert red.returncode == 1, red.stdout + red.stderr
    assert UNIX_NAME in red.stdout


@pytest.mark.parametrize("dropped", ["base_needed", "head_needed"])
def test_a_needed_list_the_scope_job_did_not_hand_over_is_red(tmp_path, dropped):
    """An output GitHub drops is empty text, which is no list: never "nothing is needed"."""
    repo, base, _ = _scratch(tmp_path)
    assert _the_bed_job(tmp_path, repo, _green(base)).returncode == 0
    assert _the_bed_job(tmp_path, repo, {**_green(base), dropped: ""}).returncode == 1


def test_the_last_value_of_a_name_wins_and_an_open_block_is_an_invalid_file(tmp_path):
    out = tmp_path / "o.txt"
    out.write_text("a=1\nb<<EOF\nx\ny\nEOF\na=2\n", encoding="utf-8")
    assert _read_outputs(out) == {"a": "2", "b": "x\ny"}
    out.write_text("a=1\nb<<EOF\nx\n", encoding="utf-8")
    with pytest.raises(_OutputFileError):
        _read_outputs(out)
    out.write_text("a=1\njunk\n", encoding="utf-8")
    with pytest.raises(_OutputFileError):
        _read_outputs(out)


def _older_branch(
    tmp_path: Path,
    *,
    script_absent: bool = False,
    trusted_table: str = _HOSTED_TABLE,
    **scratch: object,
) -> "tuple[Path, str, str, str]":
    """A branch that predates a lane's move: its merge base and head hold an EMPTY table, and
    main's tip (the trusted commit, a child of the merge base) holds *trusted_table*.

    With *script_absent* the branch predates ``scripts/bed/hosted.py`` itself: its merge base and
    head lack the file, and only the trusted commit has it.
    """
    base_hosted = None if script_absent else _REAL
    repo, base, head = _scratch(tmp_path, base_table=_TABLE, base_hosted=base_hosted, **scratch)
    _git(repo, "checkout", "-q", "-b", "main-tip", base)
    _write(repo, "scripts/gate_scope.py", _with_table(_GATE_SCOPE, trusted_table))
    if script_absent:
        _write(repo, "scripts/bed/hosted.py", _REAL)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "main moves the lane to GitHub")
    trusted = _git(repo, "rev-parse", "HEAD").strip()
    _git(repo, "checkout", "-q", "--detach", head)
    return repo, base, head, trusted


def test_a_branch_older_than_a_lanes_move_is_held_to_the_trusted_commits_list(tmp_path):
    """The merge base and the head have an empty table; main's tip hosts the lane. The lane is
    needed all the same, and `bed` is red while it has no job."""
    repo, base, head, trusted = _older_branch(tmp_path)
    done, out = _bed_scope(tmp_path, repo, base, head, trusted=trusted)
    _ran(done, out)
    assert json.loads(out["base_needed"]) == {UNIX: UNIX_NAME}
    assert json.loads(out["head_needed"]) == {}
    assert json.loads(out["run"]) == [UNIX]
    judged = _the_bed_job(tmp_path, repo, out, budget_base=base, budget_trusted=trusted)
    assert judged.returncode == 1
    assert UNIX_NAME in judged.stdout
    merge_base_only = _bed_scope(tmp_path, repo, base, head)  # the old rule: nothing needed
    assert json.loads(merge_base_only[1]["run"]) == []


def test_an_old_dependency_bump_is_held_to_the_trusted_commits_list_too(tmp_path):
    """A Dependabot-like change: no source edit, only the project file."""
    repo, base, head, trusted = _older_branch(
        tmp_path,
        head_edits_src=False,
        head_files={"pyproject.toml": '[project]\nname = "x"\n[tool.pytest.ini_options]\n'},
    )
    done, out = _bed_scope(tmp_path, repo, base, head, trusted=trusted)
    _ran(done, out)
    assert json.loads(out["base_needed"]) == {UNIX: UNIX_NAME}
    assert json.loads(out["run"]) == [UNIX]


def _merged(repo: Path, main_commit: str, head: str) -> str:
    """The merge commit GitHub makes for a pull request run: *main_commit* first, *head* second."""
    _git(repo, "checkout", "-q", "--detach", main_commit)
    _git(repo, "merge", "-q", "--no-ff", "-m", "merge", head)
    merged = _git(repo, "rev-parse", "HEAD").strip()
    _git(repo, "checkout", "-q", "--detach", head)
    return merged


def _pull_request(base_sha: str, head: str, merged: str) -> "dict[str, str]":
    return {
        "github.event_name": "pull_request",
        "github.event.pull_request.base.sha": base_sha,
        "github.event.pull_request.head.sha": head,
        "github.sha": merged,
    }


def test_the_range_step_gives_the_main_commit_the_run_was_merged_with_as_trusted(tmp_path):
    repo, base, head, trusted = _older_branch(tmp_path)
    merged = _merged(repo, trusted, head)
    done, out = _run_steps("budget-scope", tmp_path, repo, _pull_request(trusted, head, merged))
    assert done[0].returncode == 0, done[0].stderr
    assert (out["base"], out["head"], out["trusted"]) == (base, head, trusted)
    pushed = {"github.event_name": "push", "github.event.before": base, "github.sha": head}
    done, out = _run_steps("budget-scope", tmp_path, repo, pushed)
    assert (out["base"], out["trusted"]) == (base, base)


def test_a_branch_older_than_an_option_the_workflow_passes_is_asked_through_the_merges_script(
    tmp_path,
):
    """The workflow file is the merge commit's, so the script it passes options to must be too.

    The head's own copy does not know ``--budget-every-python`` and would refuse it.
    """
    delta = (
        "from pathlib import Path\n\nAPPROVALS_PATH = Path('approvals.json')\n"
        "if __name__ == '__main__':\n    print('v0.1.0')\n"
    )
    option = '"--budget-every-python",\n        action'
    assert _GATE_SCOPE.count(option) == 1
    repo, base, head, trusted = _older_branch(
        tmp_path,
        base_gate_scope=_GATE_SCOPE.replace(option, '"--a-former-option",\n        action'),
        head_files={"scripts/import_budget_delta.py": delta},
    )
    merged = _merged(repo, trusted, head)
    _git(repo, "checkout", "-q", "--detach", merged)  # what actions/checkout leaves
    done, out = _run_steps("budget-scope", tmp_path, repo, _pull_request(trusted, head, merged))
    assert [step.returncode for step in done] == [0, 0], done[-1].stderr
    assert (out["base"], out["head"]) == (base, head)
    assert (out["run"], out["every_python"], out["tag"]) == ("true", "false", "v0.1.0")


def test_main_moved_after_the_last_push_of_the_pull_request_needs_the_lane(tmp_path):
    """`base.sha` is the old main (an empty table); the run's merge commit has the new main as
    its first parent, and only that table hosts the lane."""
    repo, base, head, new_main = _older_branch(tmp_path)
    merged = _merged(repo, new_main, head)
    context = _pull_request(base, head, merged)  # base.sha is OLD: the merge base itself
    done, budget = _run_steps("budget-scope", tmp_path, repo, context)
    assert done[0].returncode == 0, done[0].stderr
    assert budget["trusted"] == new_main
    assert budget["trusted"] != base
    _, old_rule = _bed_scope(tmp_path, repo, budget["base"], budget["head"], "pull_request")
    assert json.loads(old_rule["run"]) == [], "the old base.sha as the judge would need nothing"
    scoped, out = _bed_scope(
        tmp_path, repo, budget["base"], budget["head"], "pull_request", trusted=budget["trusted"]
    )
    _ran(scoped, out)
    assert json.loads(out["run"]) == [UNIX]


def test_a_github_sha_that_is_no_merge_of_the_head_is_red(tmp_path):
    repo, _base, head, trusted = _older_branch(tmp_path)
    for merged in (head, trusted):  # not a merge at all; and no merge parent is the head
        done, _ = _run_steps("budget-scope", tmp_path, repo, _pull_request(trusted, head, merged))
        assert done[0].returncode != 0, merged
        assert "is not a merge whose second parent is the head" in done[0].stderr
    _git(repo, "checkout", "-q", "-b", "other-head", trusted)
    _write(repo, "other.txt", "x\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "other")
    other = _git(repo, "rev-parse", "HEAD").strip()
    wrong = _merged(repo, trusted, other)  # a merge, but of some other commit than the head
    done, _ = _run_steps("budget-scope", tmp_path, repo, _pull_request(trusted, head, wrong))
    assert done[0].returncode != 0


@pytest.mark.parametrize(
    ("trusted_table", "expected"),
    [(_HOSTED_TABLE, [UNIX]), (_TABLE, [])],
    ids=["trusted table filled", "trusted table empty"],
)
def test_a_branch_older_than_the_script_is_held_to_the_trusted_list_not_red(
    tmp_path, trusted_table, expected
):
    """Neither the merge base nor the head has scripts/bed/hosted.py, main's tip has: the head's
    answer is empty and the trusted answer stands, whatever its table says."""
    repo, base, head, trusted = _older_branch(
        tmp_path, script_absent=True, trusted_table=trusted_table
    )
    assert not (repo / "scripts/bed/hosted.py").exists()
    done, out = _bed_scope(tmp_path, repo, base, head, trusted=trusted)
    _ran(done, out)
    assert json.loads(out["head_needed"]) == {}
    assert json.loads(out["run"]) == expected
    assert "the head's answer is empty" in "".join(d.stdout for d in done)
    judged = _the_bed_job(tmp_path, repo, out, budget_base=base, budget_trusted=trusted)
    assert judged.returncode == (1 if expected else 0), judged.stdout + judged.stderr


def test_a_head_that_deleted_the_script_its_merge_base_had_is_still_red(tmp_path):
    repo, base, head = _scratch(tmp_path)
    _git(repo, "rm", "-q", "scripts/bed/hosted.py")
    _git(repo, "commit", "-qm", "delete it")
    head = _git(repo, "rev-parse", "HEAD").strip()
    done, _ = _bed_scope(tmp_path, repo, base, head)
    assert done[-1].returncode != 0, "the head's answer fails the scope job"
    assert "deleted it" in done[-1].stderr


def test_bed_ymls_own_run_on_an_older_branch_lists_the_lanes_the_merged_table_leaves(tmp_path):
    """The merged tree has main's script and table: it runs, and leaves the hosted lane out."""
    repo, _base, head, trusted = _older_branch(tmp_path, script_absent=True)
    merged = _merged(repo, trusted, head)
    workspace = _checkout(tmp_path, repo, merged)
    ran = subprocess.run(
        [sys.executable, "scripts/bed/hosted.py", "lanes", "--event", "pull_request"],
        cwd=workspace,
        env=_env(tmp_path),
        capture_output=True,
        text=True,
        check=False,
    )
    assert ran.returncode == 0, ran.stderr
    assert UNIX not in ran.stdout, "the lane is hosted by the merged table: bed.yml leaves it out"


def test_every_lanes_copies_are_ones_the_bed_can_start_in_a_view_that_holds_the_guest():
    from scripts.build_busybox_guest_images import bed_copies

    for key, lane in hosted.RUNNER_LANES.items():
        if lane.copies:
            assert bed_copies(lane.copies), key
            assert "busybox" in lane.labs.split(","), key
