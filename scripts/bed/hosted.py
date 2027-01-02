"""Which lab-bed lanes a change needs on GitHub, which of them ran, and the verdict on them.

A lane that a pull request runs in place of the local gate is one of ``gate_scope.HOSTED_LANES``:
a CI job runs it on a runner (``.github/workflows/bed.yml``). GitHub counts a skipped job as
passed, so an always-running job (``bed`` in ``ci.yml``) decides instead: red when the scope
calculation failed, or when a lane the change needs did not pass. This file holds the
three decisions it takes:

* ``RUNNER_LANES``: the one table of what ``bed.yml`` can run and the ``lanes`` verb that turns it
  into the job matrices of a run;
* ``needed``: the lanes ``gate_scope.plan`` names as hosted for a range, and ``scope``, which joins
  two such lists and says which still have to run;
* ``verdict``: the pure judgement of a run's jobs against that list.

It is stdlib only, bar ``scripts.gate_scope``, ``scripts.local_gate_status`` and the plan of the
old-kernel jobs (``tests/_fixtures/kmodcov_nightly_plan.py``), because CI runs it with
``uv run --no-project --with tomli python``, possibly from another checkout than the one it
judges: it puts its OWN checkout on ``sys.path`` and reads the judged one through ``--repo``.
"""

import argparse
import dataclasses
import json
import os
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(REPO_ROOT))
from scripts import gate_scope  # noqa: E402 -- path set up above
from scripts.gate_stamp_common import GateError  # noqa: E402
from scripts.local_gate_status import bed_evidence, gh_api, run_jobs  # noqa: E402
from scripts.render_chaos_guest_seed import module_kernel_release  # noqa: E402
from tests._fixtures import kmodcov_nightly_plan  # noqa: E402


@dataclass(frozen=True)
class RunnerLane:
    """What a runner needs to run one lane.

    *labs* is the view its bed holds. *firmware* and *guest_files* say which downloads of the
    guests the bed takes (``runner_bed.up`` refuses one the view does not use); a lane that takes
    either holds guests. *products* is the group of ``zephyr_guests.json`` whose Zephyr versions
    the lane builds the coverage products for (``tests/project3/product/build.sh``), or empty.
    *headers* is a lane whose runner also installs the kernel headers and the compiler for the
    module guests' kernel, so that the modules its tests build match it: the record then carries
    that release (``render_chaos_guest_seed.module_kernel_release``). *by_hand* is a lane only a
    manual run (or a caller that asks) has: a pull request never runs it.
    *name* is the lane's job name when its goal does not say it (:func:`job_name`): a soak of a
    target another row runs once. *nightly* is a lane the nightly run asks for on six nights of the
    week and *weekly* one it asks for on the seventh (:data:`NIGHTS`); a manual run without a list
    leaves both out.
    *copies* is what the lane's bed takes more than one of, as ``runner_bed up`` reads it from
    ``BED_COPIES`` (``element=count``, ``scripts/bed/guest_copies.py``), or empty.
    *workers* is how many pytest workers a lane that leaves it to ``-n auto`` runs, or empty for
    one per processor: more, for a lane whose workers mostly wait for a guest to answer.
    *kmodcov_kernel* is the one old kernel whose guests and files a lane needs (*guest_files* then
    means that kernel's), *job_minutes* the limit of its job and *lane_minutes* that of the step
    that runs it. Only such a lane has limits of its own; 0 is the workflow's.
    *records* is a lane whose job must keep one record of each item for the judge, and *judges*
    is the judge: it has no labs and no bed, and runs after the lanes that leave records.
    """

    labs: str
    firmware: bool = False
    guest_files: bool = False
    products: str = ""
    headers: bool = False
    by_hand: bool = False
    name: str = ""
    nightly: bool = False
    weekly: bool = False
    records: bool = False
    judges: bool = False
    copies: str = ""
    workers: str = ""
    kmodcov_kernel: str = ""
    job_minutes: int = 0
    lane_minutes: int = 0

    @property
    def guests(self) -> bool:
        """Whether the lane's view holds guests: the lane takes a download of them."""
        return self.firmware or self.guest_files

    @property
    def scheduled(self) -> bool:
        """Whether a night asks for the lane, and only a night or a list by hand runs it."""
        return self.nightly or self.weekly


RUNNER_LANES: "dict[str, RunnerLane]" = {
    "make coverage-bed-unix": RunnerLane("unix"),
    "make conformance-bed-unix": RunnerLane("unix", records=True),
    gate_scope.STABILITY_TUNNEL: RunnerLane("unix"),
    "make conformance-bed-guests": RunnerLane(
        "unix,busybox,embedded,chaos",
        firmware=True,
        guest_files=True,
        records=True,
        copies="bb1350=4",
        workers="8",
    ),
    "make conformance-results": RunnerLane("", judges=True),
    "make coverage-bed-guests": RunnerLane(
        "unix,busybox,embedded,chaos", firmware=True, guest_files=True, products="arm"
    ),
    "make coverage-bed-modules": RunnerLane("modules", guest_files=True, headers=True),
    gate_scope.CAPTURES_LANE: RunnerLane(
        "unix,busybox,embedded,modules",
        firmware=True,
        guest_files=True,
        products="arm",
        headers=True,
    ),
    gate_scope.STABILITY_UNIX: RunnerLane("unix,busybox", guest_files=True),
    gate_scope.STABILITY_EMBEDDED: RunnerLane("embedded", firmware=True),
    "make chaos": RunnerLane(
        "unix,busybox,chaos", guest_files=True, by_hand=True, nightly=True, weekly=True
    ),
    "make chaos-embedded": RunnerLane(
        "embedded", firmware=True, by_hand=True, nightly=True, weekly=True
    ),
    "make console-release-bed": RunnerLane(
        "embedded", firmware=True, by_hand=True, nightly=True, weekly=True
    ),
}
"""Lane key (the oracle's exact line, a soak's own or an old kernel's job's) to what ``bed.yml``
runs it on: the ONE table of what a runner can run. The command a job runs is the key itself. Every
lane is hosted, as the rows of ``HOSTED_LANES`` say, but those a night asks for (:data:`NIGHTS`):
they report only and start by hand or by a caller, and no pull request gets them."""

_SOAKS = (
    # (the single pass it repeats, its own line, its job name)
    (
        gate_scope.STABILITY_TUNNEL,
        "make stability-tunnel COUNT=1 CYCLES=5",
        "stability-tunnel-soak",
    ),
    (gate_scope.STABILITY_UNIX, "make stability-unix COUNT=10", "stability-unix-soak"),
    (gate_scope.STABILITY_EMBEDDED, "make stability-embedded COUNT=5", "stability-embedded-soak"),
)
for _once, _key, _name in _SOAKS:
    RUNNER_LANES[_key] = dataclasses.replace(
        RUNNER_LANES[_once], by_hand=True, name=_name, nightly=True, weekly=True
    )

for _job in (
    *kmodcov_nightly_plan.jobs(weekly=False),
    *kmodcov_nightly_plan.jobs(weekly=True),
):
    RUNNER_LANES[_job.command] = RunnerLane(
        "kmodcov",
        guest_files=True,
        by_hand=True,
        name=_job.name,
        nightly=not _job.weekly,
        weekly=_job.weekly,
        kmodcov_kernel=_job.kernel,
        job_minutes=_job.limit_minutes,
        lane_minutes=_job.step_minutes,
    )

GITHUB_ONLY = frozenset(
    {"make conformance-bed-unix", "make conformance-bed-guests", "make conformance-results"}
)
"""The lane keys that only a job of the run can pass: a local run's result never stands in for
one. The expected results are judged against what GitHub's own bed measured."""

NIGHTLY = "nightly"
WEEKLY = "weekly"
NIGHTS: "dict[str, tuple[str, ...]]" = {
    NIGHTLY: tuple(key for key, lane in RUNNER_LANES.items() if lane.nightly),
    WEEKLY: tuple(key for key, lane in RUNNER_LANES.items() if lane.weekly),
}
"""The lanes the nightly run asks ``bed.yml`` for, by the word that names them where a JSON list of
lane keys is asked for. Both nights have the three soaks, the two chaos lanes, the console-release
proof and every job of the old-kernel guests; the weekly one has the longer form of those jobs."""

MATRIX_LIMIT = 256
"""The most jobs GitHub makes of one matrix; it refuses the whole run above it."""

EVENTS = ("pull_request", "workflow_dispatch", "push")
"""The events :func:`lanes_for` answers for."""

GROUPS = ("unix", "guests", "results")
"""The jobs of ``bed.yml`` that run a lane, by the admission output that lists their records."""

_PAIR = 2
_PASSED = "success"
_NOT_A_RESULT = frozenset({"cancelled", "skipped"})
"""Conclusions that are neither a pass nor a failure: the lane did not run to its end."""
_LANE_JOB = r"^(?:.+ / )?{name} \(copy \d+\)$"
"""A job of a lane: its name, after any ``<caller> / `` prefix of a called workflow."""


class HostedError(ValueError):
    """An input this file refuses: an unknown lane key, a malformed list."""


def job_name(key: str) -> str:
    """Return the name of the CI job that runs lane *key*: its own, else its goal.

    Two rows of one target (a single pass and a soak) have two names, so that their jobs and
    artifacts never meet.
    """
    return RUNNER_LANES[key].name or gate_scope.goals(key)[0]


def lane_job_pattern(name: str) -> "re.Pattern[str]":
    """Return the pattern a job's name matches when it is a job of the lane named *name*."""
    return re.compile(_LANE_JOB.format(name=re.escape(name)))


def _record(key: str) -> "dict[str, str]":
    lane = RUNNER_LANES[key]
    record = {
        "lane": job_name(key),
        "command": key,
        "labs": lane.labs,
        "firmware": str(lane.firmware).lower(),
        "guest_files": str(lane.guest_files).lower(),
        "products": lane.products,
    }
    if lane.records:
        record["records"] = "true"
    if lane.copies:
        # Only for a lane that has them: a job's BED_COPIES is empty for every other record.
        record["copies"] = lane.copies
    if lane.workers:
        record["workers"] = lane.workers
    if lane.kmodcov_kernel:
        record["kmodcov_kernel"] = lane.kmodcov_kernel
        record["job_minutes"] = str(lane.job_minutes)
        record["lane_minutes"] = str(lane.lane_minutes)
    if lane.headers:
        # Only for a lane that needs it: the other lanes' records are as they were.
        record["kernel_release"] = module_kernel_release()
    return record


def lanes_for(event: str, called: str = "", copies: int = 1) -> "dict[str, list[dict[str, str]]]":
    """Return the ``unix``, ``guests`` and ``results`` matrix records of a run of *event*.

    *called* is the JSON list of keys a calling workflow asks for: exactly those, in the table's
    order, whatever the event; or a word of :data:`NIGHTS`, for that night's lanes. *copies* is how
    often the run has each lane. Otherwise a pull request runs every lane no CI job already hosts
    (``gate_scope.HOSTED_LANES``, so that no lane runs twice) and none that starts by hand
    (``RunnerLane.by_hand``), a manual run runs every lane but those of the nights, and a push runs
    none (it only fills the caches). An unknown key, an empty list, an unknown event or more jobs
    than one matrix may have (:data:`MATRIX_LIMIT`) raises :class:`HostedError`.
    """
    if called.strip() in NIGHTS:
        chosen = list(NIGHTS[called.strip()])
    elif called.strip():
        keys = _json_list(called, "the lanes asked for")
        if not keys:
            raise HostedError(
                "the lanes asked for are an empty list: nothing to run (name lane keys or the word "
                "nightly or weekly, or leave the list out for the run's own lanes)"
            )
        if not all(isinstance(k, str) for k in keys):
            raise HostedError("the lanes asked for are not a list of strings")
        unknown = [k for k in keys if k not in RUNNER_LANES]
        if unknown:
            raise HostedError(f"no runner lane is named {unknown}; they are {list(RUNNER_LANES)}")
        chosen = [k for k in RUNNER_LANES if k in keys]
    elif event == "pull_request":
        chosen = [
            k
            for k, lane in RUNNER_LANES.items()
            if k not in gate_scope.HOSTED_LANES and not lane.by_hand
        ]
    elif event == "workflow_dispatch":
        chosen = [k for k, lane in RUNNER_LANES.items() if not lane.scheduled]
    elif event == "push":
        chosen = []
    else:
        raise HostedError(f"no lanes are chosen for the event {event!r}; the events are {EVENTS}")
    grouped: "dict[str, list[dict[str, str]]]" = {group: [] for group in GROUPS}
    for key in chosen:
        lane = RUNNER_LANES[key]
        grouped["results" if lane.judges else "guests" if lane.guests else "unix"].append(
            _record(key)
        )
    for group, records in grouped.items():
        jobs = len(records) * copies
        if jobs > MATRIX_LIMIT:
            raise HostedError(
                f"{len(records)} lanes of the {group} group in {copies} copies are {jobs} jobs, "
                f"and GitHub takes at most {MATRIX_LIMIT} in one matrix: ask for fewer of either"
            )
    return grouped


def needed(repo: Path, base: str, tip: str) -> "dict[str, str]":
    """Return ``{lane key: job name}`` of the hosted lanes ``base..tip`` reaches."""
    hosted = gate_scope.plan(repo, base, tip).hosted
    return {key: gate_scope.HOSTED_LANES[key] for key in hosted}


def scope(
    needs: "Sequence[Mapping[str, str]]", evidence: "Mapping[str, str]"
) -> "tuple[list[list[str]], list[str]]":
    """Return the union of *needs* as sorted ``[key, name]`` pairs, and the keys not green."""
    pairs = sorted({(key, name) for one in needs for key, name in one.items()})
    run = sorted({key for key, _ in pairs if evidence.get(key) != _PASSED})
    return [list(pair) for pair in pairs], run


@dataclass(frozen=True)
class Verdict:
    """The judgement: whether the change may land, and the lines that say why."""

    ok: bool
    lines: "tuple[str, ...]"


def _conclusion(job: "Mapping[str, object]") -> "str | None":
    """Return a job's conclusion, or None while it has not completed."""
    if job.get("status") not in (None, "completed"):
        return None
    found = job.get("conclusion")
    return found if isinstance(found, str) else None


def _judge_lane(
    key: str, name: str, jobs: "Sequence[Mapping[str, object]]", evidence: "Mapping[str, str]"
) -> "tuple[bool, str]":
    """Return whether lane *key* (job *name*) passed, and the line that says why."""
    pattern = lane_job_pattern(name)
    mine = [job for job in jobs if pattern.match(str(job.get("name", "")))]
    results = [_conclusion(job) for job in mine]
    ended = {r for r in results if r is not None and r != _PASSED and r not in _NOT_A_RESULT}
    broke = sorted(ended)
    shown = evidence.get(key)
    if broke:
        return False, f"red   {name}: a job ended {', '.join(broke)}"
    if shown is not None and shown not in (_PASSED, "failure"):
        return (
            False,
            (
                f"red   {name}: the evidence is {shown!r}, neither success nor failure: "
                "post it again with `make gate-status`"
            ),
        )
    if shown == "failure":
        return (
            False,
            (
                f"red   {name}: the evidence says it failed: fix the cause, then push "
                "or post a green local run with `make gate-status`"
            ),
        )
    if results and all(r == _PASSED for r in results):
        return True, f"green {name}: {len(results)} of {len(results)} jobs passed"
    seen = "no job in the run"
    if results:
        seen = ", ".join(sorted({r or "not completed" for r in results}))
    if shown == _PASSED:
        return True, f"green {name}: no job passed in this run ({seen}); the evidence is green"
    if key in GITHUB_ONLY:
        return False, f"red   {name}: it did not pass ({seen}): re-run the failed jobs"
    return (
        False,
        (
            f"red   {name}: it did not pass ({seen}) and no green evidence names it: "
            "re-run the failed jobs, or post local evidence with `make gate-status`"
        ),
    )


def verdict(
    scope_result: str,
    needed: str,
    jobs: "Sequence[Mapping[str, object]] | None",
    evidence: "Mapping[str, str]",
    unread: str = "",
) -> Verdict:
    """Judge a run.

    *scope_result* is the scope job's result, *needed* its list as text, *jobs* the run's jobs
    (None when they could not be read, *unread* saying why) and *evidence*
    ``{key: "success" | "failure"}``.

    Red when the scope did not succeed or its list is not a list of ``[key, name]`` pairs; an empty
    list is green. Each pair is judged by itself (:func:`_judge_lane`); all must be green.
    """
    if scope_result != "success":
        said = f"the scope job's result is {scope_result or 'empty'}"
        return Verdict(False, (f"red   {said}: the lanes this change needs are unknown",))
    try:
        pairs = _pairs(needed)
    except HostedError as exc:
        return Verdict(False, (f"red   the lanes this change needs cannot be read: {exc}",))
    if not pairs:
        return Verdict(True, ("green this change needs no hosted bed lane",))
    if jobs is None:
        why = unread or "no reason given"
        line = (
            f"red   the statuses or jobs of this run could not be read ({why}): "
            "re-run this job alone"
        )
        return Verdict(False, (line,))
    judged = [_judge_lane(key, name, jobs, evidence) for key, name in pairs]
    return Verdict(all(ok for ok, _ in judged), tuple(line for _, line in judged))


def _json_list(text: str, what: str) -> "list":
    try:
        found = json.loads(text)
    except ValueError as exc:
        raise HostedError(f"{what} is not JSON: {exc}") from exc
    if not isinstance(found, list):
        raise HostedError(f"{what} is not a JSON list")
    return found


def _json_object(text: str, what: str) -> "dict[str, str]":
    """Parse *text* as a JSON object of strings; empty text is refused."""
    if not text.strip():
        raise HostedError(f"{what} is empty")
    try:
        found = json.loads(text)
    except ValueError as exc:
        raise HostedError(f"{what} is not JSON: {exc}") from exc
    if not isinstance(found, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in found.items()
    ):
        raise HostedError(f"{what} is not a JSON object of strings")
    return found


def _pairs(text: str) -> "list[tuple[str, str]]":
    pairs = _json_list(text, "the list")
    if not all(
        isinstance(p, list) and len(p) == _PAIR and all(isinstance(s, str) for s in p)
        for p in pairs
    ):
        raise HostedError("the list is not a list of [key, name] pairs")
    return [(p[0], p[1]) for p in pairs]


def _write_summary(lines: "Sequence[str]") -> None:
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with Path(path).open("a", encoding="utf-8") as out:
            out.write("### bed\n\n" + "\n".join(f"- {line}" for line in lines) + "\n")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    verbs = parser.add_subparsers(dest="verb", required=True)
    lanes = verbs.add_parser("lanes", help="print the job matrices of a run")
    lanes.add_argument("--event", required=True)
    lanes.add_argument(
        "--called",
        default="",
        help="JSON list of the lane keys a caller asks for, or `nightly` or `weekly`; "
        "empty is no call",
    )
    lanes.add_argument(
        "--copies", type=int, default=1, help="how often the run has each lane (bed.yml's `runs`)"
    )
    need = verbs.add_parser("needed", help="print the hosted lanes base..tip reaches, as JSON")
    need.add_argument("--repo", type=Path, default=Path.cwd())
    need.add_argument("--base", required=True)
    need.add_argument("--tip", required=True)
    join = verbs.add_parser("scope", help="join lists of needed lanes; name those still to run")
    join.add_argument(
        "--needed", action="append", required=True, help="a `needed` answer; repeat it"
    )
    _evidence_arguments(join, slug_required=False)
    judge = verbs.add_parser("verdict", help="judge a run: exit 0 when every needed lane passed")
    judge.add_argument("--scope-result", default="")
    judge.add_argument(
        "--needed", action="append", required=True, help="a `needed` answer; repeat it"
    )
    _evidence_arguments(judge, slug_required=True)
    judge.add_argument("--run-id", required=True)
    return parser


def _evidence_arguments(verb: argparse.ArgumentParser, *, slug_required: bool) -> None:
    """Add what the evidence reader needs; given neither --sha nor --tree, no evidence is read."""
    verb.add_argument(
        "--repo-slug",
        default="",
        required=slug_required,
        help="owner/repo whose statuses and run are read",
    )
    verb.add_argument("--sha", default="", help="the commit a local run posted its status on")
    verb.add_argument("--tree", default="", help="the tree that run was on")


def _evidence(args: argparse.Namespace, keys: "list[str]") -> "dict[str, str]":
    """Return the local evidence for *keys* (:func:`bed_evidence`), none when none is asked.

    Asked for by --sha and --tree together with --repo-slug (a pull request); a push gives
    an empty --sha and --tree, and every needed lane then runs. No lane needed, no read, and
    none for a lane of :data:`GITHUB_ONLY`. A
    refusal of GitHub's is ``GateError``, which is red: never "no evidence".
    """
    if not (args.sha or args.tree):
        return {}
    if not (args.sha and args.tree and args.repo_slug):
        raise HostedError("--repo-slug, --sha and --tree go together")
    keys = [key for key in keys if key not in GITHUB_ONLY]
    if not keys:
        return {}
    return bed_evidence(args.repo_slug, args.sha, args.tree, keys, api=gh_api)


def _verdict_verb(args: argparse.Namespace) -> int:
    """Join the lists, read the evidence and jobs only when a lane is needed, judge, report.

    A read GitHub refuses is a red line through the same output (and summary), never an error.
    """
    lists = [_json_object(text, "a needed list") for text in args.needed]
    pairs, _ = scope(lists, {})
    evidence: "dict[str, str]" = {}
    jobs, unread = None, ""
    if pairs:
        try:
            evidence = _evidence(args, [key for key, _ in pairs])
            jobs = run_jobs(gh_api, args.repo_slug, args.run_id)
        except (OSError, GateError) as exc:
            jobs, unread = None, str(exc)
    judged = verdict(args.scope_result, json.dumps(pairs), jobs, evidence, unread)
    print("\n".join(judged.lines))
    _write_summary(judged.lines)
    return 0 if judged.ok else 1


def main(argv: "Sequence[str] | None" = None) -> int:
    """Run one verb. Exit 0 ok (a verdict: green), 1 red or a failed read, 2 an input refused."""
    args = _parser().parse_args(argv)
    try:
        if args.verb == "lanes":
            chosen = lanes_for(args.event, args.called, args.copies)
            for group in GROUPS:
                print(f"{group}={json.dumps(chosen[group])}")
        elif args.verb == "needed":
            print(json.dumps(needed(args.repo, args.base, args.tip)))
        elif args.verb == "scope":
            lists = [_json_object(text, "a needed list") for text in args.needed]
            pairs, _ = scope(lists, {})
            pairs, run = scope(lists, _evidence(args, [key for key, _ in pairs]))
            print(f"needed={json.dumps(pairs)}")
            print(f"run={json.dumps(run)}")
        else:
            return _verdict_verb(args)
    except HostedError as exc:
        print(f"hosted: {exc}", file=sys.stderr)
        return 1 if args.verb in ("scope", "verdict") else 2
    except (gate_scope.GateScopeError, gate_scope.UnknownGoalError, GateError) as exc:
        print(f"hosted: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
