"""The ``local-gate`` commit status: what the local gate posts and CI's first job checks.

A green local gate on a landing's tip is recorded as a GitHub commit status
named ``local-gate`` on the tip commit. Its description is ``v1 tree=<tree>
base=<base> lanes=<digest>``: the committed tree that was gated, the ``main``
the diff was taken against, and a digest of the lane keys the gate-scope
oracle named for that diff. The status is an attestation, not a proof: it says
the author's machine ran the tip lanes on that tree, and CI's ``gate-admission``
job recomputes the same description from the pushed head and refuses a mismatch.

A hosted lane (``gate_scope.HOSTED_LANES``) a developer ran on the local bed has a status of
its own, ``bed-local/<slug of the lane key>``, whose description is ``v1 tree=<tree>
lane=<digest of the key> at=<when the run ended, UTC>``: the evidence ``ci.yml``'s
``bed-scope`` and ``bed`` read (:func:`bed_evidence`). ``local-gate`` never waits for it and
its digest does not change.

A head that needs no local gate (a plan that stamps no lane, ``gate_scope.Plan.needs_local_gate``,
or a pull request that is Dependabot's alone, :func:`not_dependabots_alone`) is given the status
by ``stamp-ungated`` (:func:`stamp_ungated`), run with ``main``'s code once CI passed. ``await``
runs in ``gate-admission`` with the HEAD's own code, so it only decides whether CI starts: it
passes a plan that stamps no lane at once and never decides whether a head may merge. The ruleset
requires ``local-gate``.

This file is the only writer and the only reader of that status, and of the
CI verdict the release consults (:func:`ci_verdict`, read by
``release_record.py pending``): ``post`` and ``fail`` write it, ``await`` and
``admit`` verify it. It is stdlib only
because CI runs it with ``uv run --no-project --with tomli python``; the
``await`` command imports ``scripts.gate_scope`` lazily for the same reason.
"""

import argparse
import hashlib
import json
import re
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

CONTEXT = "local-gate"
"""The commit-status context the local gate posts."""

VERSION = "v1"
DIGEST_LEN = 12
DESCRIPTION_LEN = 113
"""Length of a formatted description (GitHub caps a status description at 140)."""

ADMISSION_JOB = "gate-admission"
WORKFLOW = "ci.yml"
OWNER_APPROVAL = "owner-approval"
"""The pull-request status ``owner-approval.yml`` posts (``scripts/owner_approval.py``)."""
EXCLUDED_FROM_VERDICT = [CONTEXT, ADMISSION_JOB, OWNER_APPROVAL]
"""Required contexts the CI verdict does not read from the run: the status, its verifier,
and the maintainer's approval, which no ``ci.yml`` push run has."""

REPO_ROOT = Path(__file__).resolve().parent.parent

REQUIRED_CONTEXTS_FILE = ".github/required_contexts.json"

_DESCRIPTION_RE = re.compile(
    rf"^{VERSION} tree=([0-9a-f]{{40}}) base=([0-9a-f]{{40}}) lanes=([0-9a-f]{{{DIGEST_LEN}}})$"
)
_UNPARSABLE = "gh returned unparsable JSON"
_RUN_FIELDS = "databaseId,status,conclusion,url,createdAt"
_REMEDY = "run make gate-tip on this head, then make gate-status"


@dataclass(frozen=True)
class Description:
    """What a ``local-gate`` status says it gated."""

    tree: str
    base: str
    lane_digest: str


def lane_digest(keys: "list[str]") -> str:
    """Return the short digest of the lane keys a gate ran (or a plan names)."""
    return hashlib.sha256("\n".join(keys).encode()).hexdigest()[:DIGEST_LEN]


def lane_slug(key: str) -> str:
    """Return a readable, unique file stem: 40 folded characters plus 8 hex of the key's digest.

    The ONE spelling of a lane's name in a file name (the gate's stamp store) and in a status
    context (:func:`lane_context`).
    """
    folded = re.sub(r"[^A-Za-z0-9.-]", "_", key[:40])
    return f"{folded}-{hashlib.sha256(key.encode()).hexdigest()[:8]}"


LANE_CONTEXT_PREFIX = "bed-local/"
"""The status context of a hosted lane a developer ran locally: prefix, then :func:`lane_slug`."""

_LANE_DESCRIPTION_RE = re.compile(
    rf"^{VERSION} tree=([0-9a-f]{{40}}) lane=([0-9a-f]{{{DIGEST_LEN}}})(?: at=(.*))?$"
)
_LANE_TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def lane_context(key: str) -> str:
    """Return the status context that carries a local run of lane *key*."""
    return f"{LANE_CONTEXT_PREFIX}{lane_slug(key)}"


def lane_time(written_at: str) -> str:
    """Return the store's ``written_at`` (ISO 8601 with an offset) as UTC, whole seconds, ``Z``."""
    when = datetime.fromisoformat(written_at)
    return when.astimezone(timezone.utc).strftime(_LANE_TIME_FORMAT)


def lane_description(tree: str, key: str, at: str) -> str:
    """Return the description of the local run of *key* on *tree* that ended at *at*.

    The status says when the RUN ended (:func:`lane_time`), never when it was posted: a post is
    a repeat of a result the store holds, and a late one must not outrank a newer run.
    """
    return f"{VERSION} tree={tree} lane={lane_digest([key])} at={at}"


def format_description(d: Description) -> str:
    """Return the status description text for *d*."""
    return f"{VERSION} tree={d.tree} base={d.base} lanes={d.lane_digest}"


def parse_description(text: str) -> "Description | None":
    """*text* as a :class:`Description`, or ``None`` when it is not a ``v1`` description."""
    match = _DESCRIPTION_RE.match(text)
    return Description(*match.groups()) if match else None


def expected(plan) -> Description:  # noqa: ANN001 -- a gate_scope plan; this module imports none
    """Return the description a green gate of *plan* posts and an admission recomputes."""
    return Description(plan.tree, plan.base_sha, lane_digest(plan.stamped))


@dataclass(frozen=True)
class GhResult:
    """One ``gh`` invocation's outcome."""

    status: int
    stdout: str
    stderr: str


GhRunner = Callable[["list[str]"], GhResult]
"""Runs ``gh <args>``; the tests substitute a fake."""


GH_TIMEOUT = 30.0
"""Seconds one ``gh`` call may take: a post under the store lock holds it this long at most."""


def run_gh(args: "list[str]", *, timeout: float = GH_TIMEOUT) -> GhResult:
    """Run ``gh`` with *args*, bounded by *timeout* seconds."""
    try:
        done = subprocess.run(  # noqa: S603
            ["gh", *args],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError:
        return GhResult(127, "", "gh: not found on PATH")
    except subprocess.TimeoutExpired:
        return GhResult(124, "", f"gh timed out after {timeout:g}s")
    return GhResult(done.returncode, done.stdout, done.stderr)


GH_API_TIMEOUT = 120.0
"""Seconds one ``gh api`` call may take: a job's log is large."""


def gh_api(
    endpoint: str,
    jq: "str | None" = None,
    *,
    paginate: bool = False,
    timeout: float = GH_API_TIMEOUT,
    gh: "GhRunner | None" = None,
) -> str:
    """Return ``gh api <endpoint>``'s output, filtered by *jq* if given, or raise ``OSError``.

    *paginate* follows every page, for a listing that must be whole (a run's
    jobs). Never for a query that wants the newest row of a long history: it
    would walk the history. *gh* runs the command in place of :func:`run_gh`.
    """
    args = ["api", endpoint]
    if paginate:
        args.append("--paginate")
    if jq is not None:
        args += ["--jq", jq]
    result = gh(args) if gh else run_gh(args, timeout=timeout)
    if result.status != 0:
        raise OSError(f"gh api {endpoint}: {result.stderr.strip() or result.status}")
    return result.stdout


def gh_bytes(endpoint: str) -> bytes:
    """Return what ``gh api <endpoint>`` answers as it is, for a file; raise ``OSError``."""
    try:
        done = subprocess.run(  # noqa: S603
            ["gh", "api", endpoint],  # noqa: S607
            capture_output=True,
            timeout=GH_API_TIMEOUT,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise OSError(f"gh api {endpoint}: {exc}") from exc
    if done.returncode != 0:
        raise OSError(f"gh api {endpoint}: {done.stderr.decode(errors='replace').strip()}")
    return done.stdout


def gh_rows(api: "Callable[..., str]", endpoint: str, jq: str) -> "list[dict]":
    """Return every row of a paginated list, read through *api* (:func:`gh_api`).

    The ONE reader of a paged ``gh api`` list: every page, one JSON object a line (a paginated
    answer is not one JSON document). Raises ``OSError`` naming the reason when GitHub does
    not answer, the answer is not JSON, or a row is not an object.
    """
    listing = api(endpoint, jq, paginate=True)
    try:
        rows = [json.loads(line) for line in listing.splitlines() if line.strip()]
    except ValueError as exc:
        raise OSError(f"gh api {endpoint}: the answer is not JSON ({exc})") from exc
    if not all(isinstance(row, dict) for row in rows):
        raise OSError(f"gh api {endpoint}: a row is not an object")
    return rows


def run_jobs(
    api: "Callable[..., str]", slug: str, run_id: str, *, attempts: str = "latest"
) -> "list[dict]":
    """Return every job of run *run_id*, read through *api* (:func:`gh_api`).

    *attempts* is GitHub's ``filter``: ``"latest"`` (the default) the latest attempt's jobs,
    ``"all"`` those of every attempt.

    The ONE reader of a run's jobs: every page, one JSON object a line (a paginated
    answer is not one JSON document). Raises ``OSError`` naming the reason when GitHub
    does not answer or the answer is not JSON.
    """
    endpoint = f"repos/{slug}/actions/runs/{run_id}/jobs?filter={attempts}&per_page=100"
    return gh_rows(api, endpoint, ".jobs[]")


def poll(
    predicate: "Callable[[], bool]",
    *,
    timeout_s: float,
    interval: float,
    sleep: "Callable[[float], None]" = time.sleep,
    clock: "Callable[[], float]" = time.monotonic,
) -> bool:
    """Probe *predicate* until it holds or *timeout_s* seconds have passed; True once it held.

    The deadline is read from *clock*, so a slow probe (a ``gh`` call can take
    seconds) spends the budget too; *interval* seconds are slept between two
    probes. A *timeout_s* of 0 probes once and never sleeps.

    This is not ``otto.utils.wait_for``: CI's admission job runs this module
    with ``uv run --no-project``, where ``otto`` is not importable.
    """
    deadline = clock() + timeout_s
    while True:
        if predicate():
            return True
        if clock() >= deadline:
            return False
        sleep(interval)


@dataclass(frozen=True)
class PostOutcome:
    """Whether a status was posted, and the remedy in words when it was not."""

    ok: bool
    message: str
    no_commit: bool
    warning: str = ""


def _post(
    slug: str,
    sha: str,
    *,
    state: str,
    description: str,
    gh: GhRunner,
    context: str = CONTEXT,
) -> GhResult:
    """Post a status on *sha*, ``local-gate`` unless *context* says otherwise: the one writer."""
    return gh(
        [
            "api",
            "-X",
            "POST",
            f"repos/{slug}/statuses/{sha}",
            "-f",
            f"state={state}",
            "-f",
            f"context={context}",
            "-f",
            f"description={description}",
        ]
    )


def _outcome(result: GhResult) -> PostOutcome:
    if result.status == 0:
        return PostOutcome(True, "", False)
    if "No commit found" in result.stderr + result.stdout:
        return PostOutcome(False, "push the branch, then make gate-status", True)
    return PostOutcome(False, result.stderr.strip(), False)


def post_status(
    slug: str, sha: str, desc: Description, *, state: str, gh: GhRunner = run_gh
) -> PostOutcome:
    """Post the ``local-gate`` status for *sha* in *state* (``success`` or ``failure``)."""
    return _outcome(_post(slug, sha, state=state, description=format_description(desc), gh=gh))


def post_lane_status(
    slug: str, sha: str, tree: str, key: str, *, state: str, at: str, gh: GhRunner = run_gh
) -> PostOutcome:
    """Post the ``bed-local/...`` status of the run of lane *key* on *tree* that ended at *at*."""
    result = _post(
        slug,
        sha,
        state=state,
        description=lane_description(tree, key, at),
        gh=gh,
        context=lane_context(key),
    )
    outcome = _outcome(result)
    if outcome.ok and state == "success" and _posted_before_it_ended(result.stdout, at):
        return PostOutcome(
            True,
            "",
            False,
            f"{key}: GitHub stamped the post earlier than the run's end time {at}, so the "
            "success will not count: this machine's clock is ahead of GitHub's",
        )
    return outcome


def _posted_before_it_ended(response: str, at: str) -> bool:
    """Return whether the POST *response*'s ``created_at`` is earlier than the run's end *at*."""
    try:
        created = _run_time(json.loads(response).get("created_at"))
    except (ValueError, AttributeError):
        return False
    ended = _run_time(at)
    return created is not None and ended is not None and created < ended


def _run_time(text: "str | None") -> "datetime | None":
    """Return the UTC time of a status's ``at=`` field, or None when it is missing or unparsable."""
    if not text:
        return None
    try:
        return datetime.strptime(text, _LANE_TIME_FORMAT).replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def bed_evidence(
    slug: str,
    sha: str,
    tree: str,
    keys: "list[str]",
    *,
    api: "Callable[..., str]" = gh_api,
) -> "dict[str, str]":
    """Return ``{key: "success" | "failure"}`` for the lanes of *keys* a local run speaks for.

    Evidence is per lane key, exactly: only the statuses of the lane's own context count (a
    whole lane's result never stands in for a part's). The latest run among them decides, by
    the ``at=`` of the description (when the run ended), never by when it was posted; at the
    same second a failure wins. Every status of the commit is read, not the newest of each
    context. One attestation is one (state, at), however often it is posted, and its time is its
    EARLIEST post. A status of another tree or lane digest, in another state than success or
    failure, or that does not parse counts as none. So does a success with no readable ``at=``,
    and a success whose ``at=`` is later than its earliest post (a run cannot end after GitHub
    heard of it); a failure without a readable ``at=`` stays a failure and outranks everything.
    A clock that runs behind, or a first post long after the run, cannot be told from the
    statuses alone. A key with no evidence is absent. An answer GitHub cannot give raises
    ``GateError``: never "no evidence", never green.
    """
    from scripts.gate_stamp_common import GateError  # lazy: stdlib-only at import

    endpoint = f"repos/{slug}/commits/{sha}/statuses?per_page=100"
    try:
        rows = gh_rows(api, endpoint, ".[]")
    except OSError as exc:
        raise GateError(f"the local lane statuses of {sha[:12]} could not be read: {exc}") from exc
    found: "dict[str, str]" = {}
    for key in keys:
        runs: "dict[tuple[str, str | None], datetime | None]" = {}
        for row in rows:
            parsed = _LANE_DESCRIPTION_RE.match(str(row.get("description", "")))
            state = row.get("state")
            if row.get("context") != lane_context(key) or parsed is None:
                continue
            if state not in ("success", "failure"):
                continue
            if parsed.group(1) != tree or parsed.group(2) != lane_digest([key]):
                continue
            known = [
                t
                for t in (runs.get((state, parsed.group(3))), _run_time(row.get("created_at")))
                if t
            ]
            runs[(state, parsed.group(3))] = min(known) if known else None
        best: "tuple[datetime, int] | None" = None
        for (state, at), posted in runs.items():
            when = _run_time(at)
            if state == "success" and (when is None or (posted is not None and when > posted)):
                continue
            rank = (when or datetime.max.replace(tzinfo=timezone.utc), int(state == "failure"))
            if best is None or rank > best:
                best, found[key] = rank, state
    return found


def head_success(slug: str, sha: str, *, gh: GhRunner = run_gh) -> "dict | None":
    """Return *sha*'s successful ``local-gate`` status row, whoever posted it, or ``None``.

    The row's description may be a gate's ``v1`` one or one GitHub's ``stamp-ungated`` wrote;
    :func:`head_status` is the question whether it attests a plan. ``None`` also covers a sha
    GitHub does not know yet (404 or 422: the endpoint can lag a push). Any other ``gh``
    failure (permissions, auth, network, no ``gh``) raises ``GateError`` carrying ``gh``'s
    words, so it never reads as "nobody gated".
    """
    result = gh(["api", f"repos/{slug}/commits/{sha}/status"])
    if result.status != 0:
        if "HTTP 404" in result.stderr or "HTTP 422" in result.stderr:
            return None
        from scripts.gate_stamp_common import GateError  # lazy: stdlib-only at import time

        raise GateError(result.stderr.strip() or f"gh exited {result.status}")
    try:
        statuses = json.loads(result.stdout).get("statuses", [])
    except (ValueError, AttributeError):
        return None
    for status in statuses:
        if status.get("context") == CONTEXT and status.get("state") == "success":
            return status
    return None


def head_status(slug: str, sha: str, *, gh: GhRunner = run_gh) -> "Description | None":
    """Return the ``v1`` description of *sha*'s successful ``local-gate`` status, or ``None``.

    A success whose description is not a ``v1`` one (GitHub's own stamp) attests no plan, so it
    is ``None`` here; :func:`head_success` says whether any success is there.
    """
    found = head_success(slug, sha, gh=gh)
    return None if found is None else parse_description(found.get("description", ""))


def _mismatches(posted: Description, want: Description) -> "list[str]":
    fields = [("tree", "tree"), ("base", "base"), ("lane digest", "lane_digest")]
    return [name for name, attr in fields if getattr(posted, attr) != getattr(want, attr)]


def await_status(
    slug: str,
    sha: str,
    want: Description,
    *,
    gh: GhRunner = run_gh,
    timeout_s: float = 300.0,
    interval: float = 10.0,
    sleep: "Callable[[float], None]" = time.sleep,
    clock: "Callable[[], float]" = time.monotonic,
) -> "list[str]":
    """``[]`` when *sha* carries a ``local-gate`` success matching *want*, else the remedy lines."""
    found: list[Description] = []

    def probe() -> bool:
        posted = head_status(slug, sha, gh=gh)
        if posted is not None:
            found.append(posted)
        return posted is not None

    poll(probe, timeout_s=timeout_s, interval=interval, sleep=sleep, clock=clock)
    if not found:
        return [
            f"gate-admission: no local-gate success on {sha[:12]} after {timeout_s:g}s",
            _REMEDY,
        ]
    differing = _mismatches(found[-1], want)
    if not differing:
        return []
    head = f"gate-admission: local-gate on {sha[:12]} does not match this head: "
    return [head + ", ".join(differing), _REMEDY]


@dataclass(frozen=True)
class Verdict:
    """What CI's push run says about the required jobs."""

    green: bool
    pending: bool
    run_url: str
    detail: "list[str]"
    unread: bool = False
    """No run was read: none exists yet, or ``gh`` could not list or view it (``detail`` says)."""
    skipped: bool = False
    """The run is green, and skipped every job but the admission (``scripts/tested_tree.py``)."""


def ci_refusal(verdict: Verdict, main_sha: str) -> str:
    """Why *verdict*, read once, does not certify main's tip, or ``""`` when it is green.

    A pending run names the run to wait for: the reader never waits itself.
    """
    on = f"main's CI on {main_sha[:12]}"
    if verdict.unread:
        return f"{on} cannot be read: {'; '.join(verdict.detail)}"
    if verdict.pending:
        return f"{on} is still running; wait for {verdict.run_url}"
    if not verdict.green:
        return f"{on} is not green: {', '.join(verdict.detail)}; {verdict.run_url}"
    return ""


def required_contexts(path: Path) -> "list[str]":
    """Return the required check names, from the committed JSON list at *path*."""
    return json.loads(path.read_text())


class RequiredContextsError(ValueError):
    """The required-contexts file cannot be read or parsed."""


def required_contexts_under(repo: Path, path: Path) -> "list[str]":
    """Return the required check names at *path*, resolved against *repo* when relative.

    A file that cannot be read or parsed raises :class:`RequiredContextsError`:
    ``cannot read the required contexts <path>: <cause>``.
    """
    resolved = path if path.is_absolute() else repo / path
    try:
        return required_contexts(resolved)
    except (OSError, ValueError) as exc:
        raise RequiredContextsError(f"cannot read the required contexts {resolved}: {exc}") from exc


@dataclass(frozen=True)
class _Fetched:
    """A ``gh`` JSON answer: *data* when it parsed, else *error* in one line."""

    data: "dict | None"
    error: str


def _gh_json(result: GhResult) -> "_Fetched":
    """Parse a gh result's stdout as JSON, or name why it cannot be."""
    if result.status != 0:  # a failure is never an empty error, which reads as "no run"
        return _Fetched(None, result.stderr.strip() or f"gh exited {result.status}")
    try:
        return _Fetched({"value": _documents(result.stdout)}, "")
    except ValueError:
        return _Fetched(None, _UNPARSABLE)


def _documents(text: str) -> object:
    """Parse *text* as one JSON document, or as the several that ``gh api --paginate`` prints.

    ``gh`` before 2.48 (no ``--slurp``) prints one array per page back to back; they are one
    list here. Anything else that is more than one document is no JSON answer.
    """
    decoder, at, found = json.JSONDecoder(), 0, []
    while True:
        while at < len(text) and text[at].isspace():
            at += 1
        if at >= len(text):
            break
        value, at = decoder.raw_decode(text, at)
        found.append(value)
    if not found:
        return []
    if len(found) == 1:
        return found[0]
    if not all(isinstance(value, list) for value in found):
        raise ValueError("several documents that are not all arrays")
    return [row for page in found for row in page]


def _newest_run(
    slug: str,
    sha: str,
    event: str,
    fields: str,
    *,
    gh: GhRunner,
    timeout_s: float,
    interval: float,
    sleep: "Callable[[float], None]",
    clock: "Callable[[], float]",
) -> "_Fetched":
    """Return the newest ``ci.yml`` run of *event* on *sha* (as ``data``), polling until one exists.

    ``data`` is ``None`` when no run appeared. ``error`` is then empty when the
    listing answered with no run, and names the failure when the last lookup
    failed (``gh``'s complaint, or ``_UNPARSABLE`` for an answer that is not a list).
    """
    found = _Fetched(None, "")

    def probe() -> bool:
        nonlocal found
        listing = ["run", "list", "--repo", slug, "--workflow", WORKFLOW, "--event", event]
        fetched = _gh_json(gh([*listing, "--commit", sha, "--json", fields, "--limit", "20"]))
        runs = None if fetched.data is None else fetched.data["value"]
        if fetched.data is None:
            found = fetched
        elif not isinstance(runs, list):
            found = _Fetched(None, _UNPARSABLE)
        elif runs:
            found = _Fetched(max(runs, key=lambda run: run.get("createdAt", "")), "")
        else:
            found = _Fetched(None, "")
        return found.data is not None

    poll(probe, timeout_s=timeout_s, interval=interval, sleep=sleep, clock=clock)
    return found


def _view_run(slug: str, run_id: object, *, gh: GhRunner) -> "_Fetched":
    """Return the run's jobs, url, status and conclusion as ``data``, or gh's complaint."""
    fetched = _gh_json(
        gh(["run", "view", "--repo", slug, str(run_id), "--json", "jobs,url,status,conclusion"])
    )
    value = (fetched.data or {}).get("value")
    if isinstance(value, dict):
        return _Fetched(value, "")
    return _Fetched(None, fetched.error or _UNPARSABLE)


def ci_verdict(
    slug: str,
    sha: str,
    required: "list[str]",
    *,
    gh: GhRunner = run_gh,
    appear_s: float = 110.0,
    interval: float = 10.0,
    sleep: "Callable[[float], None]" = time.sleep,
    clock: "Callable[[], float]" = time.monotonic,
) -> Verdict:
    """Judge the newest ``ci.yml`` push run on *sha* by its required jobs only.

    Waits up to *appear_s* seconds for the run to exist; a listing that fails
    is no verdict, its cause in ``detail``.
    """
    picked = _newest_run(
        slug,
        sha,
        "push",
        _RUN_FIELDS,
        gh=gh,
        timeout_s=appear_s,
        interval=interval,
        sleep=sleep,
        clock=clock,
    )
    run = picked.data
    if run is None:
        detail = [f"no ci.yml push run on {sha[:12]}"]
        detail += [picked.error] if picked.error else []
        return Verdict(False, False, "", detail, unread=True)
    return judge_run(slug, run["databaseId"], run.get("url", ""), required, gh=gh)


def judge_run(
    slug: str, run_id: object, url: str, required: "list[str]", *, gh: GhRunner = run_gh
) -> Verdict:
    """Judge one run by the jobs of *required* that a run has; *url* names it if it is unread."""
    fetched = _view_run(slug, run_id, gh=gh)
    view = fetched.data
    if view is None:
        return Verdict(False, False, url, [fetched.error], unread=True)
    jobs = {job["name"]: job for job in view.get("jobs", [])}
    run_done = view.get("status") == "completed"
    detail: list[str] = []
    pending = False
    for name in (n for n in required if n not in EXCLUDED_FROM_VERDICT):
        job = jobs.get(name)
        if job is None:
            if run_done:
                detail.append(f"{name}: no job")
            else:
                pending = True
        elif job.get("status") != "completed":
            pending = True
        elif job.get("conclusion") != "success":
            detail.append(f"{name}: {job.get('conclusion')}")
    if detail and run_done and view.get("conclusion") == "cancelled":  # by a newer landing
        detail = ["it was cancelled; start that run again"]
    others = {job.get("conclusion") for name, job in jobs.items() if name != ADMISSION_JOB}
    skipped = run_done and view.get("conclusion") == "success" and others == {"skipped"}
    green = not detail and not pending
    return Verdict(green, pending, view.get("url", url), detail, skipped=skipped)


def admit_pr_run(
    slug: str,
    sha: str,
    *,
    gh: GhRunner = run_gh,
    wait_s: float = 600.0,
    interval: float = 10.0,
    sleep: "Callable[[float], None]" = time.sleep,
    clock: "Callable[[], float]" = time.monotonic,
) -> int:
    """Re-run a failed ``gate-admission`` job of *sha*'s pull-request run; the exit code."""
    picked = _newest_run(
        slug,
        sha,
        "pull_request",
        "databaseId,status,url,createdAt",
        gh=gh,
        timeout_s=0,
        interval=0,
        sleep=sleep,
        clock=clock,
    )
    if picked.error:
        print(f"gate-status: cannot list the pull request's runs: {picked.error}", file=sys.stderr)
        return 1
    run = picked.data
    if run is None:
        print("no pull request run yet")
        return 0
    conclusion: list[str] = []
    failed: list[str] = []

    def admission_done() -> bool:
        fetched = _view_run(slug, run["databaseId"], gh=gh)
        if fetched.data is None:  # a failed read stops the wait: it is not "not done yet"
            failed.append(fetched.error)
            return True
        for job in fetched.data.get("jobs", []):
            if job["name"] == ADMISSION_JOB and job.get("status") == "completed":
                conclusion.append(job.get("conclusion") or "")
                return True
        return False

    if not poll(admission_done, timeout_s=wait_s, interval=interval, sleep=sleep, clock=clock):
        print(f"gate-admission did not finish: {run.get('url', '')}", file=sys.stderr)
        return 1
    if failed:
        print(f"gate-status: cannot read the pull request's run: {failed[-1]}", file=sys.stderr)
        return 1
    if conclusion[-1] == "success":
        return 0
    rerun = gh(["run", "rerun", "--repo", slug, str(run["databaseId"]), "--failed"])
    if rerun.status != 0:
        print(rerun.stderr.strip(), file=sys.stderr)
        return 1
    return 0


DEPENDABOT = "dependabot[bot]"
"""The login of the pull requests (and their commits) that are admitted without a local gate."""


def not_dependabots_alone(
    slug: str, base: str, sha: str, author: str, *, gh: GhRunner = run_gh
) -> str:
    """Return why *sha*'s pull request is not Dependabot's alone, or ``""`` when it is.

    The ONE place that decides it: a Dependabot pull request merges on green CI and the
    maintainer's approval, with no local gate. It is Dependabot's alone when *author*, the login
    of the pull request's author, is ``dependabot[bot]`` and every commit *sha* carries over
    *base* (the merge-base with the target) is Dependabot's. A branch someone pushed fixes onto
    is gated as usual, and so is one whose commit list GitHub cut off (``total_commits`` differs
    from the commits listed). A ``gh`` failure raises ``GateError``: never "Dependabot's alone".
    """
    if author != DEPENDABOT:
        return f"the pull request is not Dependabot's (its author is {author or 'unknown'})"
    compared = _gh_json(gh(["api", f"repos/{slug}/compare/{base}...{sha}"]))
    if compared.data is None:
        from scripts.gate_stamp_common import GateError  # lazy: stdlib-only at import time

        raise GateError(f"cannot list the commits of {sha[:12]} over {base[:12]}: {compared.error}")
    answer = compared.data["value"] or {}
    carried = answer.get("commits", [])
    if not carried:
        return f"{sha[:12]} carries no commits over its base"
    if answer.get("total_commits", len(carried)) != len(carried):
        return f"GitHub listed {len(carried)} of {answer.get('total_commits')} commits"
    others = [
        c.get("sha", "")[:12] for c in carried if (c.get("author") or {}).get("login") != DEPENDABOT
    ]
    if others:
        return f"it carries commits that are not Dependabot's ({', '.join(others)})"
    return ""


DEPENDABOT_DESCRIPTION = "dependabot: CI-only, no local gate (docs/contributing.md)"
"""The ``local-gate`` description of a stamped Dependabot-only head; never a ``v1`` description."""

NO_LANE_DESCRIPTION = "no local gate needed: the plan stamps no lane (docs/contributing.md)"
"""The ``local-gate`` description of a stamped head whose plan stamps no lane; never ``v1``."""


class _HeadMovedError(Exception):
    """The pull request's head is no longer the SHA a run was for: its newer head has a run."""


def _fetch_head(repo: Path, number: object, sha: str) -> str:
    """Fetch pull request *number*'s head into *repo* as objects only; return why not, or ``""``.

    The head's commit is fetched by ``refs/pull/<n>/head`` (a fork's head lives nowhere else;
    the project is public, so no token is needed) and ``FETCH_HEAD`` must be *sha*, else
    :class:`_HeadMovedError`. Nothing of it is checked out, run or imported.
    """
    from scripts.gate_stamp_common import run_git

    fetched = run_git(
        repo, "fetch", "--no-tags", "--no-recurse-submodules", "origin", f"refs/pull/{number}/head"
    )
    if fetched.returncode != 0:
        return f"cannot fetch refs/pull/{number}/head: {fetched.stderr.strip()}"
    now = run_git(repo, "rev-parse", "FETCH_HEAD^{commit}")
    if now.returncode != 0:
        return f"cannot read FETCH_HEAD of refs/pull/{number}/head: {now.stderr.strip()}"
    if now.stdout.strip() != sha:
        raise _HeadMovedError(
            f"#{number}'s head moved to {now.stdout.strip()[:12]} since {sha[:12]}; "
            "its newer head has a run of its own"
        )
    return ""


def _stamped_lanes(repo: Path, base_sha: str, sha: str) -> "list[str]":
    """Return the lanes main's oracle stamps over merge-base(*base_sha*, *sha*)..*sha*.

    The plan is read through git alone: ``gate_scope.plan`` shows sources and parses them, and
    runs or imports none of the head's. Raises ``GateError`` when git or the oracle cannot answer.
    """
    from scripts import gate_scope
    from scripts.gate_stamp_common import GateError, run_git

    try:
        found = run_git(repo, "merge-base", base_sha, sha)
        if found.returncode != 0:
            raise GateError(f"cannot find the merge base of {base_sha[:12]} and {sha[:12]}")
        return gate_scope.plan(repo, found.stdout.strip(), sha).stamped
    except (gate_scope.GateScopeError, gate_scope.UnknownGoalError) as err:
        raise GateError(f"cannot compute the plan of {sha[:12]}: {err}") from err


def stamp_ungated(
    slug: str,
    sha: str,
    *,
    repo: "Path | None" = None,
    gh: GhRunner = run_gh,
) -> "tuple[int, str]":
    """Post ``local-gate`` success on *sha* when it heads a pull request that needs no local gate.

    The ONE function that decides it, run by CI's ``local-gate-stamp`` workflow with ``main``'s
    code once the CI run on *sha* passed. *sha* is stamped only when it heads an open pull
    request against ``main`` AND (that pull request is Dependabot's alone OR ``main``'s plan over
    merge-base(base, *sha*)..*sha* stamps no lane), and only when it carries no ``local-gate``
    status of any state, read right before the post, after the plan: a red gate stays red, a
    gate posted while the plan was computed is kept, and a green one is there already. Every
    other head is gated with ``make gate-tip``. Returns ``(exit code, what happened)``: a head
    that is not stamped is exit 0, and a ``gh`` or git failure is 1.
    """
    sys.path.insert(0, str(REPO_ROOT))  # run by path, only scripts/ is on sys.path
    # the open pull requests against main, every page: `commits/<sha>/pulls` answers nothing
    # for a fork's head, which lives in another project
    listing = f"repos/{slug}/pulls?state=open&base=main&per_page=100"
    pulls = _gh_json(gh(["api", "--paginate", listing]))
    if pulls.data is None:
        return 1, f"cannot list the pull requests of {sha[:12]}: {pulls.error}"
    heads = [
        pr
        for pr in pulls.data["value"]
        if pr.get("state") == "open"
        and (pr.get("head") or {}).get("sha") == sha
        and (pr.get("base") or {}).get("ref") == "main"
    ]
    if not heads:
        return 0, f"{sha[:12]} heads no open pull request against main; nothing to stamp"
    pr = heads[0]
    number = pr.get("number")
    base = (pr.get("base") or {}).get("sha", "")
    from scripts.gate_stamp_common import GateError

    try:
        why_not = not_dependabots_alone(
            slug, base, sha, (pr.get("user") or {}).get("login", ""), gh=gh
        )
    except GateError as err:
        return 1, str(err)
    if not why_not:
        description = DEPENDABOT_DESCRIPTION
    else:
        root = repo or REPO_ROOT
        try:
            failed = _fetch_head(root, number, sha)
        except _HeadMovedError as moved:
            return 0, str(moved)
        if failed:
            return 1, failed
        try:
            lanes = _stamped_lanes(root, base, sha)
        except GateError as err:
            return 1, str(err)
        if lanes:
            return 0, (
                f"#{number} needs a local gate: its plan stamps {', '.join(lanes)}; "
                "it is gated with make gate-tip"
            )
        description = NO_LANE_DESCRIPTION
    return _post_unless_gated(slug, sha, number, description, gh=gh)


def _post_unless_gated(
    slug: str, sha: str, number: object, description: str, *, gh: GhRunner
) -> "tuple[int, str]":
    """Post ``local-gate`` success with *description* unless *sha* carries a status of any state.

    Read right before the post, so a gate posted while the plan was computed is kept.
    """
    status = _gh_json(gh(["api", f"repos/{slug}/commits/{sha}/status"]))
    if status.data is None:
        return 1, f"cannot read the statuses of {sha[:12]}: {status.error}"
    rows = (status.data["value"] or {}).get("statuses", [])
    posted = [row for row in rows if row.get("context") == CONTEXT]
    if posted:
        return (
            0,
            f"#{number} already carries local-gate ({posted[0].get('state')}); nothing to post",
        )
    result = _post(slug, sha, state="success", description=description, gh=gh)
    if result.status != 0:
        return 1, f"cannot post local-gate on {sha[:12]}: {result.stderr.strip()}"
    return 0, f"stamped local-gate on #{number}'s head {sha[:12]}: {description}"


def _stamp_ungated_command(args: argparse.Namespace) -> int:
    code, message = stamp_ungated(args.repo_slug, args.sha)
    print(message, file=sys.stderr if code else sys.stdout)
    return code


def _post_command(args: argparse.Namespace, state: str) -> int:
    outcome = post_status(
        args.repo_slug, args.sha, Description(args.tree, args.base, args.digest), state=state
    )
    if not outcome.ok:
        print(outcome.message, file=sys.stderr)
    return 0 if outcome.ok else 1


def _await_command(args: argparse.Namespace) -> int:
    sys.path.insert(0, str(REPO_ROOT))  # run by path, only scripts/ is on sys.path
    try:
        from scripts import gate_scope  # lazy: only this command needs the classifier
        from scripts.gate_stamp_common import GateError
    except ImportError as err:
        print(f"gate-admission: cannot load the oracle: {err}", file=sys.stderr)
        return 1
    try:
        plan = gate_scope.plan(Path(args.repo), args.base, args.sha)
        want = expected(plan)
    # git could not answer, or the oracle met a lane it does not classify (gate_tip's
    # pre-push check refuses that in one line too); any other error is a bug and propagates
    except (GateError, gate_scope.GateScopeError, gate_scope.UnknownGoalError) as err:
        print(f"gate-admission: cannot compute the expected description: {err}", file=sys.stderr)
        return 1
    if not plan.needs_local_gate:
        print(
            "gate-admission: this head's plan stamps no lane; CI starts, and GitHub posts "
            "local-gate once CI is green"
        )
        return 0
    try:
        lines = await_status(
            args.repo_slug,
            args.sha,
            want,
            timeout_s=args.attempts * args.interval,
            interval=args.interval,
        )
    except GateError as err:
        print(f"gate-admission: cannot read the local-gate status: {err}", file=sys.stderr)
        return 1
    if lines:
        print("\n".join(lines), file=sys.stderr)
    return 1 if lines else 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("post", "fail"):
        sub = commands.add_parser(name)
        for flag in ("--repo-slug", "--sha", "--tree", "--base", "--digest"):
            sub.add_argument(flag, required=True)
    wait = commands.add_parser("await")
    for flag in ("--repo-slug", "--sha", "--base"):
        wait.add_argument(flag, required=True)
    wait.add_argument("--repo", default=".")
    wait.add_argument("--attempts", type=int, default=30)
    wait.add_argument("--interval", type=float, default=10.0)
    stamp = commands.add_parser("stamp-ungated")
    for flag in ("--repo-slug", "--sha"):
        stamp.add_argument(flag, required=True)
    admit = commands.add_parser("admit")
    for flag in ("--repo-slug", "--sha"):
        admit.add_argument(flag, required=True)
    return parser


def main(argv: "list[str] | None" = None) -> int:
    """Run the command line: post, fail, await, admit, stamp-ungated."""
    args = _parser().parse_args(argv)
    if args.command == "post":
        return _post_command(args, "success")
    if args.command == "fail":
        return _post_command(args, "failure")
    if args.command == "await":
        return _await_command(args)
    if args.command == "stamp-ungated":
        return _stamp_ungated_command(args)
    return admit_pr_run(args.repo_slug, args.sha)


if __name__ == "__main__":
    sys.exit(main())
