"""The ``owner-approval`` status: a pull request merges on the maintainer's approval.

The maintainer's own pull request passes at once. Anyone else's waits, as a
``pending`` status, until the maintainer's latest deciding review approves the
head commit: a later push or a dismissal puts it back to waiting, and an
approval from anyone else counts for nothing. Only the maintainer's "Request
changes" turns it to ``failure``. ``owner-approval.yml`` runs this once
``owner-approval-trigger.yml`` completes on a pull request event or a review,
and it posts the verdict as the ``owner-approval`` commit status.

It is a commit status, not the job's own pass or fail, because a job can only
end green or red: "not approved yet" would read as a failure on every pull
request still waiting. The job itself goes red only when it could not read the
pull request or post the status.

It judges and stamps the pull request's head as it is when the run reads it,
not the head the triggering event named: runs share one concurrency group per
branch, so a later run may cancel an earlier one, and the last run must leave
the newest head stamped. The pull requests come from the triggering run
(``--pr``); a fork's run names none, so then they are the open pull requests
from the triggering run's branch (``--head``, ``owner:branch``).

It is stdlib only because CI runs it with the runner's ``python3``.
"""

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))  # run by path, only scripts/ is on sys.path
from scripts.local_gate_status import (  # noqa: E402
    OWNER_APPROVAL,
    GhRunner,
    run_gh,
)

DECIDING = ("APPROVED", "CHANGES_REQUESTED", "DISMISSED")
"""Review states that change the owner's verdict; a plain comment changes nothing."""

SUCCESS, PENDING, FAILURE = "success", "pending", "failure"
"""The commit-status states this posts."""

DESCRIPTION_LIMIT = 140
"""GitHub refuses a status description longer than this."""


@dataclass(frozen=True)
class Decision:
    """The status to post, and the line that says why (its description)."""

    state: str
    reason: str


def decide(*, author: str, owner: str, head_sha: str, reviews: "list[dict]") -> Decision:
    """Judge one pull request from its author, head commit and reviews (oldest first)."""
    if author == owner:
        return Decision(SUCCESS, f"opened by {owner}")
    deciding = [
        r
        for r in reviews
        if (r.get("user") or {}).get("login") == owner and r.get("state") in DECIDING
    ]
    if not deciding:
        return Decision(PENDING, f"waiting for {owner} to approve")
    last = deciding[-1]
    if last["state"] == "CHANGES_REQUESTED":
        return Decision(FAILURE, f"{owner} requested changes")
    if last["state"] == "DISMISSED":
        return Decision(PENDING, f"{owner}'s review was dismissed; waiting for a new approval")
    if last.get("commit_id") != head_sha:
        approved = (last.get("commit_id") or "")[:12]
        return Decision(
            PENDING,
            f"{owner} approved {approved}, not the head {head_sha[:12]};"
            " waiting for a new approval",
        )
    return Decision(SUCCESS, f"{owner} approved {head_sha[:12]}")


@dataclass(frozen=True)
class PullRequest:
    """What the verdict reads: the author, the head as it is now, and the reviews."""

    author: str
    head_sha: str
    reviews: "list[dict]"


def _read(slug: str, number: int, *, gh: GhRunner) -> PullRequest:
    """Read the pull request's author, its live head and its reviews, oldest first."""
    pull = gh(["api", f"repos/{slug}/pulls/{number}"])
    if pull.status != 0:
        raise RuntimeError(f"cannot read pull request {number}: {pull.stderr.strip()}")
    try:
        read = json.loads(pull.stdout)
        author = read["user"]["login"]
        head_sha = read["head"]["sha"]
    except (json.JSONDecodeError, KeyError, TypeError) as exc:
        raise RuntimeError(
            f"cannot read the author and head of pull request {number}: {exc!r}"
        ) from exc
    listed = gh(["api", "--paginate", f"repos/{slug}/pulls/{number}/reviews", "--jq", ".[]"])
    if listed.status != 0:
        raise RuntimeError(f"cannot read the reviews of {number}: {listed.stderr.strip()}")
    try:
        reviews = [json.loads(line) for line in listed.stdout.splitlines() if line.strip()]
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"cannot read the reviews of {number}: {exc}") from exc
    return PullRequest(author, head_sha, reviews)


def _find(slug: str, head: str, *, gh: GhRunner) -> "list[int]":
    """Return the open pull requests from branch *head* (``owner:branch``).

    By branch, not by commit: a run superseded by a newer push still finds the
    pull request, and stamps its live head.
    """
    listed = gh(
        [
            "api",
            "--paginate",
            "-X",
            "GET",
            f"repos/{slug}/pulls",
            "-f",
            "state=open",
            "-f",
            f"head={head}",
            "-f",
            "per_page=100",
            "--jq",
            ".[]",
        ]
    )
    if listed.status != 0:
        raise RuntimeError(f"cannot list the open pull requests: {listed.stderr.strip()}")
    try:
        pulls = [json.loads(line) for line in listed.stdout.splitlines() if line.strip()]
        return [int(p["number"]) for p in pulls]
    except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
        raise RuntimeError(f"cannot read the open pull requests: {exc!r}") from exc


def _judge(slug: str, number: int, owner: str, *, target_url: str, gh: GhRunner) -> Decision:
    """Read pull request *number*, judge it and post the status on its live head."""
    pull = _read(slug, number, gh=gh)
    decision = decide(author=pull.author, owner=owner, head_sha=pull.head_sha, reviews=pull.reviews)
    _post(slug, pull.head_sha, decision, target_url=target_url, gh=gh)
    return decision


def _post(slug: str, sha: str, decision: Decision, *, target_url: str, gh: GhRunner) -> None:
    """Post *decision* as the ``owner-approval`` status on *sha*."""
    argv = [
        "api",
        "-X",
        "POST",
        f"repos/{slug}/statuses/{sha}",
        "-f",
        f"state={decision.state}",
        "-f",
        f"context={OWNER_APPROVAL}",
        "-f",
        f"description={decision.reason[:DESCRIPTION_LIMIT]}",
    ]
    if target_url:
        argv += ["-f", f"target_url={target_url}"]
    posted = gh(argv)
    if posted.status != 0:
        raise RuntimeError(f"cannot post the status on {sha[:12]}: {posted.stderr.strip()}")


def main(argv: "list[str] | None" = None, *, gh: GhRunner = run_gh) -> int:
    """Judge each pull request and post its status; exit 0 (all posted) or 2 (any not)."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--repo-slug", required=True)
    parser.add_argument(
        "--pr", default="", help="the triggering run's pull request numbers, space-separated"
    )
    parser.add_argument("--head", default="", help="the triggering run's branch, owner:branch")
    parser.add_argument("--owner", required=True)
    parser.add_argument("--target-url", default="", help="the run the status links to")
    args = parser.parse_args(argv)
    try:
        numbers = [int(n) for n in args.pr.split()]
    except ValueError:
        parser.error(f"--pr takes pull request numbers, got {args.pr!r}")
    failed = 0
    try:
        if not numbers:
            if not args.head:
                parser.error("give --pr, or --head to find the pull request by its branch")
            numbers = _find(args.repo_slug, args.head, gh=gh)
            if not numbers:
                print(f"{OWNER_APPROVAL}: no open pull request from {args.head}")
                return 0
    except RuntimeError as exc:
        print(f"{OWNER_APPROVAL}: {exc}", file=sys.stderr)
        return 2
    for number in numbers:
        try:
            decision = _judge(args.repo_slug, number, args.owner, target_url=args.target_url, gh=gh)
        except RuntimeError as exc:
            print(f"{OWNER_APPROVAL}: {exc}", file=sys.stderr)
            failed += 1
            continue
        print(f"{OWNER_APPROVAL}: #{number} {decision.state}: {decision.reason}")
    return 2 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
