"""The release's hold on GitHub's run of the hosted bed lanes (``make release``).

A release must see the lab tests green on both beds: its own (``make coverage`` and the other
lab stages) and GitHub's, where the lanes of ``gate_scope.HOSTED_LANES`` run on the bed of
runners. Three verbs:

``start``
    Starts the ``bed`` workflow on the current branch for every hosted lane, reads the run's id
    from GitHub's answer (``return_run_details``; an answer without one is an error, the run is
    never guessed), refuses a run whose ``head_sha`` is not the record's ``trusted_head`` and
    stores the id in the release record (``release_record.set_bed_run``).
``check``
    Judges the run once, without waiting: exit 1 when a lane is red, 0 otherwise.
``wait``
    Polls the run until it is completed and every lane is green (the event), bounded by
    ``--timeout-s`` (which only turns a hang into an error), then holds the checkout to the code
    GitHub tested (:func:`code_refusals`) and writes the judged HEAD into the record
    (``bed_head``) with the artifact of what the run measured (``bed_results``), which
    ``release_record.py certify`` requires and holds the final HEAD to.

The judgement (:func:`judge`) reads the jobs of EVERY attempt of the run: a job counts for its
lane when its step ``Run the lane`` started, so a rerun fills a gap (a job that never ran its
tests) and never replaces a red lane.
"""

import argparse
import json
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))  # run by path, only scripts/ is on sys.path
from scripts import gate_scope, release_record  # noqa: E402
from scripts.bed import hosted  # noqa: E402
from scripts.gate_stamp_common import (  # noqa: E402
    GateError,
    _git,
    differs_only_in,
    remote_slug,
)
from scripts.local_gate_status import (  # noqa: E402
    GhRunner,
    gh_api,
    gh_rows,
    poll,
    run_gh,
    run_jobs,
)
from scripts.release_preflight import checkout_refusals  # noqa: E402

WORKFLOW = "bed.yml"
POLL_INTERVAL_S = 60.0
LANE_STEP = "Run the lane"
MATRIX_FILES = frozenset(gate_scope.MEASURED_ROWS)
"""What the release's matrix stages commit after the commit GitHub tested."""
RESULTS_FILE = "conformance-results.json"
"""The measured conformance results: the file of a bed run, of its artifact and of a release."""
_RUN_FIELDS = "{status, head_sha, html_url, run_attempt}"
_SUCCESS = "success"
_SKIPPED = "skipped"


class BedError(RuntimeError):
    """The run cannot be started or judged."""


class Lane(NamedTuple):
    """One lane's result: ``red``, ``green``, ``pending`` or ``missing``, and the deciding job."""

    state: str
    job: str
    url: str


def lane_names() -> "list[str]":
    """Return the job name of every lane the release needs (``HOSTED_LANES``)."""
    return [hosted.job_name(key) for key in gate_scope.HOSTED_LANES]


def _counted(job: dict) -> bool:
    """Whether the lane's own step started and did not end skipped: the job ran its tests."""
    for step in job.get("steps") or []:
        if step.get("name") == LANE_STEP:
            return bool(step.get("started_at")) and step.get("conclusion") != _SKIPPED
    return False


def _finished(job: dict) -> bool:
    return job.get("status") == "completed"


def _judge_one(name: str, mine: "list[dict]", run_finished: bool) -> Lane:
    counted = [job for job in mine if _counted(job)]
    for job in counted:
        if _finished(job) and job.get("conclusion") != _SUCCESS:
            return Lane("red", job["name"], job.get("html_url", ""))
    green = [job for job in counted if _finished(job)]
    running = [job for job in mine if not _finished(job)]
    if green:
        if any(job in counted for job in running):
            return Lane("pending", running[0]["name"], running[0].get("html_url", ""))
        return Lane("green", green[0]["name"], green[0].get("html_url", ""))
    if running:
        return Lane("pending", running[0]["name"], running[0].get("html_url", ""))
    if not run_finished:
        return Lane("pending", name, "")
    if mine:  # a job that never ran its tests (setup failed): its page is where to rerun it
        return Lane("missing", mine[-1]["name"], mine[-1].get("html_url", ""))
    return Lane("missing", name, "")


def judge(jobs: "list[dict]", names: "list[str]", *, run_finished: bool) -> "dict[str, Lane]":
    """Return each lane of *names* judged over *jobs*, the jobs of every attempt of one run.

    Red when a counted, finished job did not succeed, whatever another attempt says. Else pending
    while a job of the lane still runs and no counted job has finished green, or while a counted
    one runs beside a green one, or while the run is unfinished and the lane has no job at all.
    Else green with one counted green job. Else ``missing``: nothing ran its tests.
    """
    judged: "dict[str, Lane]" = {}
    for name in names:
        pattern = hosted.lane_job_pattern(name)
        mine = [job for job in jobs if pattern.match(str(job.get("name", "")))]
        judged[name] = _judge_one(name, mine, run_finished)
    return judged


class _State(NamedTuple):
    lanes: "dict[str, Lane]"
    finished: bool
    attempt: int
    url: str
    results: "str | None"
    """The artifact with what copy 1 of the conformance lane measured, once the run has it."""


RESULTS_LANE = next(key for key, lane in hosted.RUNNER_LANES.items() if lane.judges)


def results_artifact(copy: "int | str", attempt: "int | str", status: str) -> str:
    """Name what ``bed.yml`` keeps the measured results under: THE ONE SPELLING."""
    return f"conformance-results-copy{copy}-attempt{attempt}-{status}"


def _results_artifact(
    api: "Callable[..., str]", slug: str, run_id: str, jobs: "list[dict]"
) -> "str | None":
    """Return the id of the artifact the green job of copy 1 of the results lane kept."""
    name = f"{hosted.job_name(RESULTS_LANE)} (copy 1)"
    attempts = [
        int(job["run_attempt"])
        for job in jobs
        if str(job.get("name", "")).endswith(name)
        and _counted(job)
        and _finished(job)
        and job.get("conclusion") == _SUCCESS
    ]
    if not attempts:
        return None
    kept = results_artifact(1, max(attempts), _SUCCESS)
    endpoint = f"repos/{slug}/actions/runs/{run_id}/artifacts?name={kept}"
    ids = [str(row["id"]) for row in gh_rows(api, endpoint, ".artifacts[]") if not row["expired"]]
    return ids[0] if len(ids) == 1 else None


def _read(api: "Callable[..., str]", slug: str, run_id: str) -> _State:
    """Read the run, its jobs of every attempt and its results artifact, then the run again.

    ``OSError``: no answer.
    """
    endpoint = f"repos/{slug}/actions/runs/{run_id}"
    try:
        run = json.loads(api(endpoint, _RUN_FIELDS))
    except ValueError as exc:
        raise OSError(f"gh api {endpoint}: the answer is not JSON ({exc})") from exc
    jobs = run_jobs(api, slug, run_id, attempts="all")
    completed = run.get("status") == "completed"
    results = _results_artifact(api, slug, run_id, jobs) if completed else None
    try:
        after = json.loads(api(endpoint, _RUN_FIELDS))
    except ValueError as exc:
        raise OSError(f"gh api {endpoint}: the answer is not JSON ({exc})") from exc
    # A rerun can start between the two reads of the run: the jobs read in between may then be
    # attempt 1's, whose greens say nothing of attempt 2, and so may the results. Finished means
    # the run was completed before the jobs and after them, as the same attempt.
    finished = (
        completed
        and after.get("status") == "completed"
        and run.get("run_attempt") == after.get("run_attempt")
    )
    lanes = judge(jobs, lane_names(), run_finished=finished)
    return _State(
        lanes,
        finished,
        int(after.get("run_attempt") or 1),
        str(after.get("html_url", "")),
        results,
    )


def _record(repo: Path) -> "release_record.Record":
    record = release_record.read(repo)
    if record is None or record.state != release_record.PENDING:
        raise BedError("no pending release record: the release has not started")
    return record


def _bed_run(repo: Path) -> "tuple[str, release_record.Record]":
    record = _record(repo)
    if not record.bed_run:
        raise BedError("the release record holds no run of the bed lanes: start the release again")
    return record.bed_run, record


def _branch(repo: Path) -> str:
    branch = _git(repo, "rev-parse", "--abbrev-ref", "HEAD").strip()
    if branch == "HEAD":
        raise BedError("HEAD is detached: the bed workflow starts on a branch")
    return branch


def start(repo: Path, remote: str, pid: int, *, gh: GhRunner, api: "Callable[..., str]") -> str:
    """Start the hosted lanes on the current branch; store and return the run's URL."""
    run = release_record.identity(pid)
    current = release_record._require(repo, run, release_record.PENDING)  # noqa: SLF001
    if current.bed_run:
        raise BedError(
            f"the record already holds run {current.bed_run}: a second start would leave "
            "two runs; start the release again"
        )
    slug = remote_slug(repo, remote)
    lanes = json.dumps(list(gate_scope.HOSTED_LANES))
    result = gh(
        [
            "api",
            "-X",
            "POST",
            f"repos/{slug}/actions/workflows/{WORKFLOW}/dispatches",
            "-f",
            f"ref={_branch(repo)}",
            "-F",
            "return_run_details=true",
            "-f",
            f"inputs[lanes]={lanes}",
        ]
    )
    if result.status != 0:
        raise BedError(
            f"GitHub refused to start {WORKFLOW}: {result.stderr.strip() or result.status}"
        )
    try:
        run_id = json.loads(result.stdout or "null")["workflow_run_id"]
    except (ValueError, TypeError, KeyError) as exc:
        raise BedError(
            f"GitHub's answer to the start names no run (no workflow_run_id): {result.stdout!r}; "
            "the run is never guessed"
        ) from exc
    try:
        said = json.loads(api(f"repos/{slug}/actions/runs/{run_id}", _RUN_FIELDS))
    except (OSError, ValueError) as exc:
        raise BedError(f"cannot read run {run_id}: {exc}") from exc
    if said.get("head_sha") != current.trusted_head:
        raise BedError(
            f"run {run_id} tests {said.get('head_sha')}, "
            f"not the trusted commit {current.trusted_head}"
        )
    release_record.set_bed_run(repo, run, str(run_id))
    return str(said.get("html_url", ""))


def _not_green(state: _State) -> "list[str]":
    return [
        f"{name} ({lane.state}{': ' + lane.url if lane.url else ''})"
        for name, lane in state.lanes.items()
        if lane.state != "green"
    ]


def _report_red(state: _State) -> "list[str]":
    red = [
        f"red   {lane.job}: {lane.url or state.url} (run {state.url})"
        for lane in state.lanes.values()
        if lane.state == "red"
    ]
    if red:
        red.append(
            "a rerun does not change a red lane: fix the cause through a pull request, "
            "then start the release again"
        )
    return red


def _say_missing(state: _State, said: "set[tuple[int, str]]") -> None:
    """Print each missing lane once per attempt, with where to rerun it."""
    for name, lane in state.lanes.items():
        if lane.state == "missing" and (state.attempt, name) not in said:
            said.add((state.attempt, name))
            print(
                f"no result for {name} in run {state.url}: "
                f"rerun this job on GitHub: {lane.url or state.url}",
                flush=True,
            )


def check(repo: Path, remote: str, *, api: "Callable[..., str]") -> int:
    """Judge the run once: 1 on a red lane or on other code than GitHub tests, 0 otherwise."""
    run_id, record = _bed_run(repo)
    head = _git(repo, "rev-parse", "HEAD").strip()
    if _other_code(code_refusals(repo, record.trusted_head or "", head)):
        return 1
    try:
        state = _read(api, remote_slug(repo, remote), run_id)
    except OSError as exc:
        print(f"release-bed: cannot read run {run_id}: {exc}", file=sys.stderr, flush=True)
        return 0
    red = _report_red(state)
    if red:
        print("\n".join(red), file=sys.stderr, flush=True)
        return 1
    _say_missing(state, set())
    return 0


def code_refusals(repo: Path, trusted_head: str, head: str) -> "list[str]":
    """Return why *head* and the checkout are not the code GitHub tested; empty when they are.

    *head* must descend from *trusted_head* and differ from it in nothing but the matrix files
    (:func:`differs_only_in`), and the checkout must hold nothing beyond it
    (:func:`checkout_refusals`, the check the preflight and the certification make too): a
    TypeScript test edited after the judgement counts in the web gate, and GitHub never saw it.
    """
    return differs_only_in(
        repo, trusted_head, head, MATRIX_FILES, base_is="the commit GitHub tested"
    ) + checkout_refusals(repo)


def _other_code(refusals: "list[str]") -> bool:
    """Print *refusals*, if any; True when there are some."""
    if refusals:
        print(
            "release-bed: the code is not the code GitHub tested:\n  " + "\n  ".join(refusals),
            file=sys.stderr,
            flush=True,
        )
    return bool(refusals)


def wait(
    repo: Path,
    remote: str,
    *,
    timeout_s: float,
    api: "Callable[..., str]",
    sleep: "Callable[[float], None]",
    clock: "Callable[[], float]",
) -> int:
    """Wait for the run to complete with every lane green, then hold the code to its commit."""
    run_id, record = _bed_run(repo)
    slug = remote_slug(repo, remote)
    said: "set[tuple[int, str]]" = set()
    last: "list[_State | None]" = [None]
    stop = [False]
    awaited: "list[list[str]]" = [[]]

    def settled() -> bool:
        try:
            state = _read(api, slug, run_id)
        except OSError as exc:
            print(
                f"release-bed: cannot read run {run_id}: {exc}; polling again",
                file=sys.stderr,
                flush=True,
            )
            return False
        last[0] = state
        red = _report_red(state)
        if red:
            print("\n".join(red), file=sys.stderr, flush=True)
            stop[0] = True
            return True
        _say_missing(state, said)
        pending = [name for name, lane in state.lanes.items() if lane.state == "pending"]
        if pending and pending != awaited[0]:
            print(f"waiting for GitHub's run {state.url}: {', '.join(pending)}", flush=True)
        awaited[0] = pending
        return state.finished and all(lane.state == "green" for lane in state.lanes.values())

    poll(settled, timeout_s=timeout_s, interval=POLL_INTERVAL_S, sleep=sleep, clock=clock)
    state = last[0]
    if stop[0]:
        return 1
    if state is None:
        print(
            f"release-bed: run {run_id} was never read; lanes not green: {', '.join(lane_names())}",
            file=sys.stderr,
            flush=True,
        )
        return 1
    if not (state.finished and all(lane.state == "green" for lane in state.lanes.values())):
        left = _not_green(state) or ["the run itself is not completed"]
        print(
            f"release-bed: run {state.url} was not green in {timeout_s:g}s; lanes not green: "
            + ", ".join(left),
            file=sys.stderr,
            flush=True,
        )
        return 1
    if state.results is None:
        print(
            f"release-bed: run {state.url} is green and has no artifact with what it measured: "
            "start the release again",
            file=sys.stderr,
            flush=True,
        )
        return 1
    head = _git(repo, "rev-parse", "HEAD").strip()  # the one HEAD of this judgement
    refusals = code_refusals(repo, record.trusted_head or "", head)
    actual = _git(repo, "rev-parse", "HEAD").strip()
    if actual != head:
        refusals.append(f"HEAD is {actual}, not {head}, which was judged")
    if _other_code(refusals):
        return 1
    release_record.set_bed_head(repo, record.run, run_id, head, state.results)
    print(
        f"GitHub's bed is green on {record.trusted_head}, judged on {head}: {state.url}",
        flush=True,
    )
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="release_bed", description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("start", "check", "wait"):
        verb = sub.add_parser(name)
        verb.add_argument("--remote", required=True)
        if name == "start":
            verb.add_argument("--pid", type=int, required=True)
        if name == "wait":
            verb.add_argument("--timeout-s", type=float, required=True)
    return parser


def main(
    argv: "list[str] | None" = None,
    *,
    gh: GhRunner = run_gh,
    api: "Callable[..., str]" = gh_api,
    sleep: "Callable[[float], None]" = time.sleep,
    clock: "Callable[[], float]" = time.monotonic,
) -> int:
    """Run one verb; a refusal prints ``release-bed: <reason>`` and exits 1."""
    args = _parser().parse_args(argv)
    try:
        if args.command == "start":
            print(start(args.repo, args.remote, args.pid, gh=gh, api=api), flush=True)
            return 0
        if args.command == "check":
            return check(args.repo, args.remote, api=api)
        return wait(
            args.repo, args.remote, timeout_s=args.timeout_s, api=api, sleep=sleep, clock=clock
        )
    except (BedError, release_record.ReleaseError, GateError, OSError) as exc:
        print(f"release-bed: {exc}", file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
