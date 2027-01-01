"""scripts/release_bed.py: the judgement of a run of the hosted bed lanes, and its three verbs."""

import json
import os
from pathlib import Path

import pytest
import yaml

from scripts import gate_scope
from scripts import process_group as pg
from scripts import release_bed as rb
from scripts import release_record as rr
from scripts.bed import hosted
from tests._fixtures.fake_gh import GhReply, scripted_gh
from tests._fixtures.gitrepo import TmpGitRepo
from tests._fixtures.paths import CHECKOUT_ROOT

# It runs this project's own scripts, which run on one Python only.
pytestmark = pytest.mark.interpreter_agnostic

_started = pg.process_start(os.getpid())
assert _started is not None
RUN = rr.RunIdentity(os.getpid(), _started)
RUN_URL = "https://github.com/o/r/actions/runs/99"
LANE = "alpha"


def _job(
    lane: str = LANE,
    *,
    copy: int = 1,
    status: str = "completed",
    conclusion: "str | None" = "success",
    step: "str | None" = "success",
    started: bool = True,
    prefix: str = "",
    url: "str | None" = None,
    attempt: int = 1,
) -> dict:
    """One job of a run, as ``gh api .../jobs`` lists it; *step* is its ``Run the lane`` result."""
    steps = [{"name": "Set up job", "status": "completed", "conclusion": "success"}]
    if step is not None or started:
        steps.append(
            {
                "name": "Run the lane",
                "status": "completed" if step else "in_progress",
                "conclusion": step,
                "started_at": "2026-12-31T10:00:00Z" if started else None,
            }
        )
    return {
        "name": f"{prefix}{lane} (copy {copy})",
        "status": status,
        "conclusion": conclusion,
        "run_attempt": attempt,
        "html_url": url or f"{RUN_URL}/job/{lane}-{copy}",
        "steps": steps,
    }


def _running(lane: str = LANE, **kw: object) -> dict:
    return _job(lane, status="in_progress", conclusion=None, step=None, **kw)  # type: ignore[arg-type]


def _judge(jobs: "list[dict]", *, finished: bool = True) -> rb.Lane:
    return rb.judge(jobs, [LANE], run_finished=finished)[LANE]


# ---- the judgement, row by row ----


def test_a_counted_finished_job_that_did_not_succeed_is_red() -> None:
    lane = _judge([_job(conclusion="failure", step="failure", url="u")])
    assert lane == rb.Lane("red", f"{LANE} (copy 1)", "u")


def test_a_job_that_failed_its_tree_check_after_the_lane_passed_is_red() -> None:
    assert _judge([_job(conclusion="failure", step="success")]).state == "red"


def test_a_cancelled_lane_that_had_started_is_red() -> None:
    assert _judge([_job(conclusion="cancelled", step="cancelled")]).state == "red"


def test_a_counted_green_job_is_green() -> None:
    lane = _judge([_job(url="u")])
    assert lane == rb.Lane("green", f"{LANE} (copy 1)", "u")


def test_a_counted_job_still_running_with_no_green_is_pending() -> None:
    assert _judge([_running(started=True)]).state == "pending"


def test_an_uncounted_job_still_running_with_no_green_is_pending() -> None:
    assert _judge([_running(started=False)]).state == "pending"
    assert _judge([_running(started=False)], finished=False).state == "pending"


def test_an_unfinished_run_with_no_job_for_the_lane_yet_is_pending() -> None:
    assert _judge([], finished=False).state == "pending"


def test_a_counted_job_running_beside_a_green_one_is_pending() -> None:
    assert _judge([_job(copy=1), _running(copy=2)]).state == "pending"


def test_an_uncounted_job_running_beside_a_green_one_does_not_hold_it_back() -> None:
    assert _judge([_job(copy=1), _running(copy=2, started=False)]).state == "green"


def test_a_lane_with_no_job_at_all_in_a_finished_run_is_missing_never_green() -> None:
    assert _judge([]).state == "missing"
    assert _judge([_job("beta")]).state == "missing"


def test_a_job_whose_lane_step_never_started_has_no_result() -> None:
    lost = _job(conclusion="failure", step=None, started=False, url="u")  # a lost download
    assert _judge([lost]) == rb.Lane("missing", f"{LANE} (copy 1)", "u")
    skipped = _job(conclusion="success", step="skipped")
    assert _judge([skipped]).state == "missing"


def test_red_then_green_is_red_and_green_then_red_is_red() -> None:
    red = _job(copy=1, conclusion="failure", step="failure")
    green = _job(copy=2)
    assert _judge([red, green]).state == "red"
    assert _judge([green, red]).state == "red"


def test_a_rerun_of_the_failed_jobs_only_leaves_the_other_lanes_green_from_the_first_attempt() -> (
    None
):
    jobs = [_job("a"), _job("b", conclusion="failure", step=None, started=False), _job("b", copy=2)]
    lanes = rb.judge(jobs, ["a", "b"], run_finished=True)
    assert {name: lane.state for name, lane in lanes.items()} == {"a": "green", "b": "green"}


def test_a_lane_name_is_not_taken_for_one_that_starts_with_it() -> None:
    assert rb.judge([_job("alpha-two")], [LANE], run_finished=True)[LANE].state == "missing"


def test_a_job_of_a_called_workflow_belongs_to_its_lane() -> None:
    assert _judge([_job(prefix="bed / ")]).state == "green"


def test_the_lanes_judged_are_the_hosted_lanes_by_the_name_of_their_job() -> None:
    assert rb.lane_names() == [hosted.job_name(key) for key in gate_scope.HOSTED_LANES]


# ---- the verbs ----


@pytest.fixture
def repo(tmp_path: Path) -> TmpGitRepo:
    scratch = TmpGitRepo(tmp_path / "work")
    scratch.write(
        "pyproject.toml",
        '[tool.bumpversion]\ncurrent_version = "0.18.1"\n'
        '[tool.pytest.ini_options]\ntestpaths = ["tests"]\n',
    )
    scratch.write("schemas/kmodcov_matrix.json", "{}")
    scratch.write("schemas/kmodcov_matrix.json", "{}")
    scratch.write("tests/test_a.py", "")
    scratch.write("web/src/a.ts", "")
    scratch.write("docs/index.md", "")
    # The project's own rules: what the release makes must be ignored by THEM.
    scratch.write(".gitignore", (CHECKOUT_ROOT / ".gitignore").read_text())
    scratch.commit("base")
    scratch.git("remote", "add", "origin", "https://github.com/o/r.git")
    scratch.git("checkout", "-q", "-b", "release-x")
    return scratch


def _pending(repo: TmpGitRepo, *, bed_run: "str | None" = None) -> str:
    head = repo.git("rev-parse", "HEAD").strip()
    rr.write_pending(repo.root, RUN, trusted_run="u", trusted_head=head)
    if bed_run:
        rr.set_bed_run(repo.root, RUN, bed_run)
    return head


_KEPT = '{"id": 7, "expired": false}'
"""The artifact of the measured results, as GitHub lists it."""


class _Api:
    """A scripted ``gh api``: each endpoint (a substring) has a queue of answers; the last repeats.

    An answer that is an exception is raised. ``reads`` counts the calls.
    """

    def __init__(self, run: "list[object]", jobs: "list[object]", results: object = _KEPT) -> None:
        """*run* has one entry per READ of the run: a read asks for the run twice (before and
        after the jobs), so an entry is answered twice, or is a pair for two different answers,
        or an exception that ends the read at its first question."""
        asked: "list[object]" = []
        for entry in run:
            if isinstance(entry, tuple):
                asked += list(entry)
            elif isinstance(entry, Exception):
                asked.append(entry)
            else:
                asked += [entry, entry]
        self.queues = {"/jobs?": list(jobs), "/artifacts?": [results], "/runs/99": asked}
        self.reads: "list[str]" = []

    def __call__(self, endpoint: str, jq: "str | None" = None, *, paginate: bool = False) -> str:
        self.reads.append(endpoint)
        for key, queue in self.queues.items():
            if key in endpoint:
                answer = queue.pop(0) if len(queue) > 1 else queue[0]
                if isinstance(answer, Exception):
                    raise answer
                return str(answer)
        raise AssertionError(f"unexpected read {endpoint}")


def _run_answer(head: str, *, status: str = "completed", attempt: int = 1) -> str:
    return json.dumps(
        {"status": status, "head_sha": head, "html_url": RUN_URL, "run_attempt": attempt}
    )


def _jobs_answer(jobs: "list[dict]") -> str:
    return "\n".join(json.dumps(job) for job in jobs) + "\n"


def _every_lane(**kw: object) -> "list[dict]":
    return [_job(name, **kw) for name in rb.lane_names()]  # type: ignore[arg-type]


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0
        self.slept: "list[float]" = []

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds

    def __call__(self) -> float:
        return self.now


def _main(
    repo: TmpGitRepo,
    verb: str,
    *extra: str,
    api: "_Api | None" = None,
    gh: object = None,
    clock: "_Clock | None" = None,
) -> int:
    clock = clock or _Clock()
    argv = ["--repo", str(repo.root), verb, "--remote", "origin", *extra]
    return rb.main(
        argv,
        gh=gh or scripted_gh([]),  # type: ignore[arg-type]
        api=api or _Api([_run_answer("x")], [""]),
        sleep=clock.sleep,
        clock=clock,
    )


def _start(repo: TmpGitRepo, gh: object, api: _Api) -> int:
    return _main(repo, "start", "--pid", str(os.getpid()), api=api, gh=gh)


def _dispatch(answer: str, status: int = 0) -> object:
    return scripted_gh([GhReply(["dispatches"], stdout=answer, status=status)])


def test_start_dispatches_the_hosted_lanes_on_the_branch_and_stores_the_run(
    repo: TmpGitRepo, capsys: pytest.CaptureFixture[str]
) -> None:
    head = _pending(repo)
    gh = _dispatch('{"workflow_run_id": 99, "run_url": "x"}')
    assert _start(repo, gh, _Api([_run_answer(head, status="queued")], [""])) == 0
    (call,) = gh.calls  # type: ignore[attr-defined]
    assert call[:2] == ["api", "-X"]
    assert call[2] == "POST"
    assert call[3] == "repos/o/r/actions/workflows/bed.yml/dispatches"
    assert "ref=release-x" in call
    assert "return_run_details=true" in call
    lanes = [a for a in call if a.startswith("inputs[lanes]=")]
    assert [json.loads(a.split("=", 1)[1]) for a in lanes] == [list(gate_scope.HOSTED_LANES)]
    record = rr.read(repo.root)
    assert record is not None
    assert (record.state, record.bed_run) == ("pending", "99")
    assert RUN_URL in capsys.readouterr().out


def test_start_with_no_run_id_in_the_answer_stops_and_guesses_nothing(
    repo: TmpGitRepo, capsys: pytest.CaptureFixture[str]
) -> None:
    _pending(repo)
    api = _Api([_run_answer("x")], [""])
    assert _start(repo, _dispatch(""), api) == 1  # an older API answers with nothing
    assert _start(repo, _dispatch('{"other": 1}'), api) == 1
    assert api.reads == []  # never looked for "the newest run"
    record = rr.read(repo.root)
    assert record is not None
    assert record.bed_run is None
    assert "workflow_run_id" in capsys.readouterr().err


def test_start_refuses_a_run_that_is_not_on_the_trusted_commit(
    repo: TmpGitRepo, capsys: pytest.CaptureFixture[str]
) -> None:
    head = _pending(repo)
    assert (
        _start(repo, _dispatch('{"workflow_run_id": 99}'), _Api([_run_answer("f" * 40)], [""])) == 1
    )
    err = capsys.readouterr().err
    assert head in err
    assert "f" * 40 in err
    record = rr.read(repo.root)
    assert record is not None
    assert record.bed_run is None


def test_start_stores_no_run_when_gh_refused_the_dispatch_whatever_it_answered(
    repo: TmpGitRepo, capsys: pytest.CaptureFixture[str]
) -> None:
    head = _pending(repo)
    gh = _dispatch('{"workflow_run_id": 99}', status=1)  # an otherwise valid run id
    api = _Api([_run_answer(head)], [""])
    assert _start(repo, gh, api) == 1
    assert len(gh.calls) == 1  # type: ignore[attr-defined]  # the dispatch was made
    assert api.reads == []
    record = rr.read(repo.root)
    assert record is not None
    assert record.bed_run is None
    assert "refused" in capsys.readouterr().err


def test_start_with_no_pending_record_dispatches_nothing(repo: TmpGitRepo) -> None:
    gh = _dispatch('{"workflow_run_id": 99}')
    assert _start(repo, gh, _Api([_run_answer("x")], [""])) == 1
    assert gh.calls == []  # type: ignore[attr-defined]


def test_a_restarted_release_holds_the_new_run_only(repo: TmpGitRepo) -> None:
    head = _pending(repo, bed_run="11")
    rr.write_pending(repo.root, RUN, trusted_run="u", trusted_head=head)  # the restart
    record = rr.read(repo.root)
    assert record is not None
    assert record.bed_run is None
    assert _start(repo, _dispatch('{"workflow_run_id": 99}'), _Api([_run_answer(head)], [""])) == 0
    record = rr.read(repo.root)
    assert record is not None
    assert record.bed_run == "99"


def test_check_and_wait_with_no_run_in_the_record_are_errors_never_green(
    repo: TmpGitRepo,
) -> None:
    _pending(repo)
    assert _main(repo, "check") == 1
    assert _main(repo, "wait", "--timeout-s", "0") == 1


def test_check_is_one_read_red_stops_pending_and_missing_do_not(
    repo: TmpGitRepo, capsys: pytest.CaptureFixture[str]
) -> None:
    head = _pending(repo, bed_run="99")
    red = _every_lane()
    red[0] = _job(rb.lane_names()[0], conclusion="failure", step="failure", url="https://j/1")
    api = _Api([_run_answer(head, status="in_progress")], [_jobs_answer(red)])
    assert _main(repo, "check", api=api) == 1
    out = capsys.readouterr()
    assert "https://j/1" in out.err + out.out
    assert RUN_URL in out.err + out.out
    api = _Api([_run_answer(head, status="in_progress")], [_jobs_answer([])])
    assert _main(repo, "check", api=api) == 0
    assert len(api.reads) == 3  # the run, its jobs, the run again: no waiting
    done = _Api([_run_answer(head)], [_jobs_answer([])])
    assert _main(repo, "check", api=done) == 0
    assert rb.lane_names()[0] in capsys.readouterr().out  # the missing lanes are printed


def test_check_that_cannot_read_the_run_says_so_and_does_not_stop_the_release(
    repo: TmpGitRepo, capsys: pytest.CaptureFixture[str]
) -> None:
    _pending(repo, bed_run="99")
    assert _main(repo, "check", api=_Api([OSError("gh api: 502")], [""])) == 0
    assert "502" in capsys.readouterr().err


@pytest.mark.parametrize("name", ["docs/stray.md", "docs/index.md"])
def test_check_stops_at_once_on_a_checkout_that_is_not_the_code_github_tests(
    repo: TmpGitRepo, capsys: pytest.CaptureFixture[str], name: str
) -> None:
    head = _pending(repo, bed_run="99")
    repo.write(name, "changed")
    api = _Api([_run_answer(head, status="in_progress")], [_jobs_answer([])])
    assert _main(repo, "check", api=api) == 1
    assert name in capsys.readouterr().err


def test_a_matrix_commit_does_not_stop_a_check(repo: TmpGitRepo) -> None:
    head = _pending(repo, bed_run="99")
    repo.write("schemas/kmodcov_matrix.json", '{"a": 1}')
    repo.commit("matrix")
    api = _Api([_run_answer(head, status="in_progress")], [_jobs_answer([])])
    assert _main(repo, "check", api=api) == 0


@pytest.mark.parametrize("verb", [["check"], ["wait", "--timeout-s", "600"]])
def test_a_red_lane_says_what_to_do_next(
    repo: TmpGitRepo, capsys: pytest.CaptureFixture[str], verb: "list[str]"
) -> None:
    head = _pending(repo, bed_run="99")
    red = [_job(rb.lane_names()[0], conclusion="failure", step="failure")]
    assert _main(repo, *verb, api=_Api([_run_answer(head)], [_jobs_answer(red)])) == 1
    err = capsys.readouterr().err
    assert "a rerun does not change a red lane" in err
    assert "start the release again" in err


def test_wait_says_what_it_waits_for_and_again_only_when_that_changes(
    repo: TmpGitRepo, capsys: pytest.CaptureFixture[str]
) -> None:
    head = _pending(repo, bed_run="99")
    first, second = rb.lane_names()[:2]
    rest = [j for j in _every_lane() if not j["name"].startswith((f"{first} ", f"{second} "))]
    api = _Api(
        [_run_answer(head, status="in_progress")] * 5 + [_run_answer(head)],
        [_jobs_answer([*rest, _running(first), _running(second)])] * 3
        + [_jobs_answer([*rest, _job(first), _running(second)])] * 2
        + [_jobs_answer(_every_lane())],
    )
    assert _wait(repo, api, _Clock()) == 0
    waiting = [ln for ln in capsys.readouterr().out.splitlines() if ln.startswith("waiting for")]
    assert waiting == [
        f"waiting for GitHub's run {RUN_URL}: {first}, {second}",
        f"waiting for GitHub's run {RUN_URL}: {second}",
    ]


def test_the_step_that_counts_is_the_one_each_lane_job_of_the_workflow_has() -> None:
    jobs = yaml.safe_load((CHECKOUT_ROOT / ".github/workflows/bed.yml").read_text())["jobs"]
    lanes = [job for job in jobs.values() if "matrix.record.lane" in str(job.get("name"))]
    assert len(lanes) == 3
    for job in lanes:
        assert [s.get("name") for s in job["steps"]].count(rb.LANE_STEP) == 1


def _wait(repo: TmpGitRepo, api: _Api, clock: "_Clock | None" = None, timeout: str = "600") -> int:
    return _main(repo, "wait", "--timeout-s", timeout, api=api, clock=clock)


def test_wait_is_green_only_when_the_run_is_completed_every_lane_green_and_the_code_holds(
    repo: TmpGitRepo,
) -> None:
    head = _pending(repo, bed_run="99")
    api = _Api([_run_answer(head)], [_jobs_answer(_every_lane())])
    assert _wait(repo, api) == 0


def test_wait_goes_on_while_every_lane_is_green_and_the_run_is_not_completed(
    repo: TmpGitRepo,
) -> None:
    """A rerun of every job: the lanes of attempt 1 are green, those of attempt 2 are in setup."""
    head = _pending(repo, bed_run="99")
    clock = _Clock()
    api = _Api(
        [_run_answer(head, status="in_progress", attempt=2), _run_answer(head, attempt=2)],
        [_jobs_answer(_every_lane())],
    )
    assert _wait(repo, api, clock) == 0
    assert clock.slept == [60]


def test_a_rerun_that_starts_between_the_two_reads_is_not_a_finished_run(
    repo: TmpGitRepo,
) -> None:
    """The run was completed (attempt 1) when read, attempt 2 began before the jobs were back."""
    head = _pending(repo, bed_run="99")
    clock = _Clock()
    api = _Api(
        [
            (
                _run_answer(head, attempt=1),
                _run_answer(head, status="in_progress", attempt=2),
            ),
            (_run_answer(head, attempt=2), _run_answer(head, attempt=3)),  # and another
            _run_answer(head, attempt=3),
        ],
        [_jobs_answer(_every_lane())],
    )
    assert _wait(repo, api, clock) == 0
    assert clock.slept == [60, 60]


def test_the_state_is_finished_only_when_both_reads_are_completed_with_one_attempt(
    repo: TmpGitRepo,
) -> None:
    head = _pending(repo, bed_run="99")
    jobs = _jobs_answer(_every_lane())
    same = rb._read(_Api([_run_answer(head, attempt=2)], [jobs]), "o/r", "99")
    assert same.finished
    assert same.attempt == 2
    other = _Api([(_run_answer(head, attempt=1), _run_answer(head, attempt=2))], [jobs])
    assert not rb._read(other, "o/r", "99").finished
    running = _Api([(_run_answer(head), _run_answer(head, status="queued"))], [jobs])
    assert not rb._read(running, "o/r", "99").finished


def test_wait_stops_at_the_first_red_lane_and_names_the_job_and_the_run(
    repo: TmpGitRepo, capsys: pytest.CaptureFixture[str]
) -> None:
    head = _pending(repo, bed_run="99")
    jobs = _every_lane()
    jobs[1] = _job(rb.lane_names()[1], conclusion="failure", step="failure", url="https://j/2")
    clock = _Clock()
    api = _Api([_run_answer(head, status="in_progress")], [_jobs_answer(jobs)])
    assert _wait(repo, api, clock) == 1
    assert clock.slept == []
    err = capsys.readouterr().err
    assert "https://j/2" in err
    assert RUN_URL in err


def test_wait_polls_again_when_one_read_fails_and_says_so(
    repo: TmpGitRepo, capsys: pytest.CaptureFixture[str]
) -> None:
    head = _pending(repo, bed_run="99")
    clock = _Clock()
    api = _Api([OSError("gh api: 502"), _run_answer(head)], [_jobs_answer(_every_lane())])
    assert _wait(repo, api, clock) == 0
    assert clock.slept == [60]
    assert "502" in capsys.readouterr().err


def test_wait_that_never_gets_an_answer_stops_at_the_bound_and_names_the_lanes(
    repo: TmpGitRepo, capsys: pytest.CaptureFixture[str]
) -> None:
    _pending(repo, bed_run="99")
    clock = _Clock()
    assert _wait(repo, _Api([OSError("down")], [""]), clock, timeout="180") == 1
    assert clock.now >= 180
    err = capsys.readouterr().err
    assert all(name in err for name in rb.lane_names())


def test_wait_at_the_bound_names_every_lane_that_is_not_green(
    repo: TmpGitRepo, capsys: pytest.CaptureFixture[str]
) -> None:
    head = _pending(repo, bed_run="99")
    jobs = _every_lane()
    slow = rb.lane_names()[0]
    jobs[0] = _running(slow)
    api = _Api([_run_answer(head, status="in_progress")], [_jobs_answer(jobs)])
    assert _wait(repo, api, _Clock(), timeout="120") == 1
    err = capsys.readouterr().err
    assert slow in err
    assert rb.lane_names()[1] not in err.split("not green")[-1]


def test_a_missing_lane_is_reported_once_per_attempt_and_the_wait_goes_on(
    repo: TmpGitRepo, capsys: pytest.CaptureFixture[str]
) -> None:
    head = _pending(repo, bed_run="99")
    lost = rb.lane_names()[0]
    first = [j for j in _every_lane() if not j["name"].startswith(lost)]
    api = _Api(
        [_run_answer(head, attempt=1)] * 3 + [_run_answer(head, attempt=2)],
        [_jobs_answer(first)] * 3 + [_jobs_answer(_every_lane())],
    )
    clock = _Clock()
    assert _wait(repo, api, clock) == 0
    out = capsys.readouterr().out
    assert out.count("rerun this job on GitHub") == 1  # three polls of attempt 1, one notice
    assert lost in out
    assert RUN_URL in out


def test_a_lane_still_missing_on_the_next_attempt_is_reported_again(
    repo: TmpGitRepo, capsys: pytest.CaptureFixture[str]
) -> None:
    head = _pending(repo, bed_run="99")
    lost = rb.lane_names()[0]
    first = [j for j in _every_lane() if not j["name"].startswith(lost)]
    api = _Api(
        [_run_answer(head, attempt=1), _run_answer(head, attempt=2), _run_answer(head, attempt=2)],
        [_jobs_answer(first), _jobs_answer(first), _jobs_answer(_every_lane())],
    )
    assert _wait(repo, api, _Clock()) == 0
    assert capsys.readouterr().out.count("rerun this job on GitHub") == 2


def test_a_missing_lane_that_has_a_job_names_that_job_s_page(
    repo: TmpGitRepo, capsys: pytest.CaptureFixture[str]
) -> None:
    head = _pending(repo, bed_run="99")
    lost = rb.lane_names()[0]
    jobs = [j for j in _every_lane() if not j["name"].startswith(lost)]
    jobs.append(_job(lost, conclusion="failure", step=None, started=False, url="https://j/setup"))
    assert _wait(repo, _Api([_run_answer(head)], [_jobs_answer(jobs)]), _Clock(), "0") == 1
    assert "https://j/setup" in capsys.readouterr().out


def test_a_missing_lane_that_nobody_reruns_ends_at_the_bound(repo: TmpGitRepo) -> None:
    head = _pending(repo, bed_run="99")
    jobs = _every_lane()[1:]
    clock = _Clock()
    assert _wait(repo, _Api([_run_answer(head)], [_jobs_answer(jobs)]), clock, "180") == 1
    assert clock.now >= 180


# ---- the code rule ----


def _green_api(head: str) -> _Api:
    return _Api([_run_answer(head)], [_jobs_answer(_every_lane())])


def test_the_matrix_file_may_differ_from_the_trusted_commit(repo: TmpGitRepo) -> None:
    head = _pending(repo, bed_run="99")
    repo.write("schemas/kmodcov_matrix.json", '{"b": 1}')
    repo.commit("matrix")
    assert _wait(repo, _green_api(head)) == 0


def test_a_third_committed_file_after_the_trusted_commit_is_refused(
    repo: TmpGitRepo, capsys: pytest.CaptureFixture[str]
) -> None:
    head = _pending(repo, bed_run="99")
    repo.write("schemas/kmodcov_matrix.json", '{"a": 1}')
    repo.write("scripts/other.py", "x = 1\n")
    repo.commit("more")
    assert _wait(repo, _green_api(head)) == 1
    assert "scripts/other.py" in capsys.readouterr().err


def test_a_trusted_commit_that_is_not_an_ancestor_of_head_is_refused(
    repo: TmpGitRepo, capsys: pytest.CaptureFixture[str]
) -> None:
    head = _pending(repo, bed_run="99")
    repo.git("checkout", "-q", "--orphan", "other")
    repo.write("schemas/kmodcov_matrix.json", "{}")
    repo.commit("unrelated")
    assert _wait(repo, _green_api(head)) == 1
    assert "ancestor" in capsys.readouterr().err


def test_a_staged_change_is_refused(repo: TmpGitRepo, capsys: pytest.CaptureFixture[str]) -> None:
    head = _pending(repo, bed_run="99")
    repo.write("tests/test_a.py", "x = 1\n")
    repo.git("add", "tests/test_a.py")
    assert _wait(repo, _green_api(head)) == 1
    assert "tests/test_a.py" in capsys.readouterr().err


def test_an_unstaged_change_is_refused(
    repo: TmpGitRepo, capsys: pytest.CaptureFixture[str]
) -> None:
    head = _pending(repo, bed_run="99")
    repo.write("tests/test_a.py", "x = 1\n")
    assert _wait(repo, _green_api(head)) == 1
    assert "tests/test_a.py" in capsys.readouterr().err


def test_an_ignored_python_source_under_a_test_root_is_refused(
    repo: TmpGitRepo, capsys: pytest.CaptureFixture[str]
) -> None:
    head = _pending(repo, bed_run="99")
    repo.write("src/otto/_webassets/x/y.py", "x = 1\n")  # ignored by the project's rules
    assert _wait(repo, _green_api(head)) == 1
    assert "src/otto/_webassets/x/y.py" in capsys.readouterr().err


def test_no_verb_calls_the_real_gh(repo: TmpGitRepo, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every verb, driven through its injected runners, never starts a `gh` process."""
    import subprocess

    real = subprocess.run

    def refuse_gh(argv, *args, **kwargs):
        assert argv[0] != "gh", f"a verb ran {argv}"
        return real(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", refuse_gh)
    head = _pending(repo)
    assert _start(repo, _dispatch('{"workflow_run_id": 99}'), _Api([_run_answer(head)], [""])) == 0
    api = _Api([_run_answer(head)], [_jobs_answer(_every_lane())])
    assert _main(repo, "check", api=api) == 0
    assert _wait(repo, api) == 0
    with pytest.raises(AssertionError, match="a verb ran"):
        subprocess.run(["gh", "api", "x"], check=False)  # the guard itself bites


def test_a_green_wait_writes_the_judged_head_into_the_record(repo: TmpGitRepo) -> None:
    head = _pending(repo, bed_run="99")
    repo.write("schemas/kmodcov_matrix.json", '{"a": 1}')
    repo.commit("matrix")
    judged = repo.git("rev-parse", "HEAD").strip()
    assert judged != head
    assert _wait(repo, _green_api(head)) == 0
    record = rr.read(repo.root)
    assert record is not None
    assert record.bed_head == judged
    assert record.bed_run == "99"


def test_a_green_wait_writes_the_results_of_the_last_green_job_of_copy_1(repo: TmpGitRepo) -> None:
    head = _pending(repo, bed_run="99")
    lane = hosted.job_name(rb.RESULTS_LANE)
    jobs = [*_every_lane(), _job(lane, attempt=3), _job(lane, attempt=4, copy=2)]
    api = _Api([_run_answer(head, attempt=4)], [_jobs_answer(jobs)])
    assert _wait(repo, api) == 0
    record = rr.read(repo.root)
    assert record is not None
    assert record.bed_results == "7"
    (asked,) = (one for one in api.reads if "/artifacts?" in one)
    assert asked.endswith("?name=conformance-results-copy1-attempt3-success")


@pytest.mark.parametrize("kept", ["", '{"id": 7, "expired": true}'], ids=["none", "expired"])
def test_a_green_run_without_its_measured_results_is_no_judgement(
    repo: TmpGitRepo, kept: str, capsys: pytest.CaptureFixture[str]
) -> None:
    head = _pending(repo, bed_run="99")
    api = _Api([_run_answer(head)], [_jobs_answer(_every_lane())], kept)
    assert _wait(repo, api) == 1
    assert "no artifact with what it measured" in capsys.readouterr().err
    record = rr.read(repo.root)
    assert record is not None
    assert (record.bed_head, record.bed_results) == (None, None)


def test_a_rerun_that_starts_while_the_results_are_looked_up_ends_nothing(repo: TmpGitRepo) -> None:
    head = _pending(repo, bed_run="99")
    rerun = _run_answer(head, status="in_progress", attempt=2)
    api = _Api([(_run_answer(head), rerun)], [_jobs_answer(_every_lane())])
    assert _wait(repo, api, timeout="0") == 1
    assert any("/artifacts?" in one for one in api.reads)
    record = rr.read(repo.root)
    assert record is not None
    assert (record.bed_head, record.bed_results) == (None, None)


def test_a_wait_that_stops_writes_no_judged_head(repo: TmpGitRepo) -> None:
    head = _pending(repo, bed_run="99")
    repo.write("scripts/other.py", "x = 1\n")
    repo.commit("more")
    assert _wait(repo, _green_api(head)) == 1
    red = _every_lane()
    red[0] = _job(rb.lane_names()[0], conclusion="failure", step="failure")
    assert _wait(repo, _Api([_run_answer(head)], [_jobs_answer(red)])) == 1
    record = rr.read(repo.root)
    assert record is not None
    assert record.bed_head is None


# ---- what is untracked in the roots the release reads, and what the release itself makes ----


def test_an_untracked_file_under_a_root_the_release_reads_is_refused_at_the_end(
    repo: TmpGitRepo, capsys: pytest.CaptureFixture[str]
) -> None:
    head = _pending(repo, bed_run="99")
    repo.write("web/src/x.test.ts", "")
    assert _wait(repo, _green_api(head)) == 1
    assert "web/src/x.test.ts" in capsys.readouterr().err


# schemas/ is not here: the project ignores everything in it but the two committed files.
@pytest.mark.parametrize("root", ["docs", "src", "tests"])
def test_an_untracked_file_under_each_root_the_preflight_names_is_refused_at_the_end(
    repo: TmpGitRepo, root: str, capsys: pytest.CaptureFixture[str]
) -> None:
    head = _pending(repo, bed_run="99")
    repo.write(f"{root}/stray_note.txt", "x")
    assert _wait(repo, _green_api(head)) == 1
    assert f"{root}/stray_note.txt" in capsys.readouterr().err


_MADE_BY_THE_RELEASE = (
    "web/node_modules/pkg/index.js",  # web-install
    "web/coverage/lcov.info",  # the TypeScript coverage
    "src/otto/_webassets/covapp/index.html",  # the web build
    "src/otto/_webassets/monitor/dist/index.html",
    "docs/_build/html/index.html",  # the docs build
    "docs/_static/generated/shot.png",
    "docs/architecture/support-matrix.md",  # rendered by the docs build
    "docs/cli/cov/instrumenting/kmodcov-matrix.md",
    "dist/otto_sh-0.0.0-py3-none-any.whl",  # wheel-check
    "reports/junit/x.xml",  # the lanes' reports and the record
    "reports/release/record.json.tmp",
    "tests/project5/build/lib/plt32_to_pc32.py",  # the kernel library the e2e fixtures build
    "tests/project_ctr/build/runtime.tar",
    "src/otto/__pycache__/x.cpython-310.pyc",
)


def test_the_files_the_release_itself_makes_do_not_stop_wait_or_certify(
    repo: TmpGitRepo,
) -> None:
    """Judged by the project's own .gitignore, as wait and as certify see them."""
    head = _pending(repo, bed_run="99")
    for name in _MADE_BY_THE_RELEASE:
        repo.write(name, "x")
    assert _wait(repo, _green_api(head)) == 0
    rr.certify(repo.root, RUN, head=head, tree="t", version="0.18.1")
    record = rr.read(repo.root)
    assert record is not None
    assert record.state == "certified"


def test_every_message_of_the_three_verbs_is_flushed(
    repo: TmpGitRepo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the output in a file Python buffers a notice until the end, up to four hours."""
    seen: "list[bool]" = []

    def spy(*args: object, **kwargs: object) -> None:
        seen.append(kwargs.get("flush") is True)

    monkeypatch.setattr(rb, "print", spy, raising=False)
    head = _pending(repo)
    lost = rb.lane_names()[0]
    short = [j for j in _every_lane() if not j["name"].startswith(lost)]
    assert _start(repo, _dispatch('{"workflow_run_id": 99}'), _Api([_run_answer(head)], [""])) == 0
    assert _main(repo, "check", api=_Api([_run_answer(head)], [_jobs_answer(short)])) == 0
    assert _main(repo, "check", api=_Api([OSError("down")], [""])) == 0
    api = _Api(
        [_run_answer(head)] * 2 + [_run_answer(head, attempt=2)],
        [_jobs_answer(short)] * 2 + [_jobs_answer(_every_lane())],
    )
    assert _wait(repo, api) == 0
    red = _every_lane()
    red[0] = _job(lost, conclusion="failure", step="failure")
    assert (
        _main(repo, "wait", "--timeout-s", "0", api=_Api([_run_answer(head)], [_jobs_answer(red)]))
        == 1
    )
    assert _main(repo, "wait", "--timeout-s", "0", api=_Api([OSError("x")], [""])) == 1
    assert seen
    assert all(seen), "a message of the verbs was printed without flush=True"


def test_the_rerun_of_a_red_lane_with_the_same_job_name_stays_red_and_asks_for_every_attempt(
    repo: TmpGitRepo,
) -> None:
    head = _pending(repo, bed_run="99")
    name = rb.lane_names()[0]
    jobs = _every_lane()[1:]
    jobs += [_job(name, conclusion="failure", step="failure"), _job(name)]  # attempt 1, then 2
    api = _Api([_run_answer(head, attempt=2)], [_jobs_answer(jobs)])
    assert _wait(repo, api) == 1
    assert any("filter=all" in read for read in api.reads), api.reads
    assert not any("filter=latest" in read for read in api.reads)


def test_start_refuses_a_record_that_already_holds_a_run(repo: TmpGitRepo) -> None:
    """A second start would leave two runs, one of them judged for nothing."""
    head = _pending(repo, bed_run="11")
    gh = _dispatch('{"workflow_run_id": 99}')
    assert _start(repo, gh, _Api([_run_answer(head)], [""])) == 1
    assert gh.calls == []  # type: ignore[attr-defined]
    record = rr.read(repo.root)
    assert record is not None
    assert record.bed_run == "11"


def test_a_head_that_moves_while_wait_checks_is_refused_and_not_judged(
    repo: TmpGitRepo, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """One HEAD per judgement: compare it, store it, and refuse if HEAD is another at the end."""
    head = _pending(repo, bed_run="99")
    real = rb.checkout_refusals

    def move_head(repo_path: Path) -> "list[str]":
        repo.write("schemas/kmodcov_matrix.json", '{"moved": 1}')
        repo.commit("a commit while wait looks at the checkout")
        return real(repo_path)

    monkeypatch.setattr(rb, "checkout_refusals", move_head)
    assert _wait(repo, _green_api(head)) == 1
    assert "HEAD" in capsys.readouterr().err
    record = rr.read(repo.root)
    assert record is not None
    assert record.bed_head is None


def test_the_judged_head_is_the_one_that_was_compared(repo: TmpGitRepo) -> None:
    head = _pending(repo, bed_run="99")
    assert _wait(repo, _green_api(head)) == 0
    record = rr.read(repo.root)
    assert record is not None
    assert record.bed_head == head
