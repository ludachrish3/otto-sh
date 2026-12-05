"""The ``owner-approval`` check: a pull request merges on the maintainer's approval.

The maintainer's own pull request passes at once. Anyone else's passes only
while the maintainer's latest deciding review approves the head commit: a
later push needs a new approval, and a "Request changes" or a dismissal takes
it back. An approval from anyone else counts for nothing here. The
``owner-approval.yml`` workflow runs it on every pull request event and every
review, and ``main``'s ruleset requires its job.

It is a guard against an accident, not against intent: every run uses the pull
request's own copy of this file and the workflow, so a change to either is read
closely in review (docs/contributing.md, "Gating a branch before it
lands"). It is stdlib only because CI runs it with the runner's ``python3``.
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


@dataclass(frozen=True)
class Decision:
    """Whether the pull request may merge, and the line that says why."""

    ok: bool
    reason: str


def decide(*, author: str, owner: str, head_sha: str, reviews: "list[dict]") -> Decision:
    """Judge one pull request from its author, head commit and reviews (oldest first)."""
    if author == owner:
        return Decision(True, f"{OWNER_APPROVAL}: opened by {owner}")
    deciding = [
        r
        for r in reviews
        if (r.get("user") or {}).get("login") == owner and r.get("state") in DECIDING
    ]
    if not deciding:
        return Decision(False, f"{OWNER_APPROVAL}: waiting for {owner} to approve")
    last = deciding[-1]
    if last["state"] != "APPROVED":
        state = last["state"].lower().replace("_", " ")
        return Decision(False, f"{OWNER_APPROVAL}: {owner}'s latest review is {state}")
    if last.get("commit_id") != head_sha:
        approved = (last.get("commit_id") or "")[:12]
        return Decision(
            False,
            f"{OWNER_APPROVAL}: {owner} approved {approved}, not the head {head_sha[:12]};"
            " a new approval is needed",
        )
    return Decision(True, f"{OWNER_APPROVAL}: {owner} approved {head_sha[:12]}")


def _read(slug: str, number: int, *, gh: GhRunner) -> "tuple[str, list[dict]]":
    """Return the pull request's author and its reviews, oldest first."""
    pull = gh(["api", f"repos/{slug}/pulls/{number}"])
    if pull.status != 0:
        raise RuntimeError(f"cannot read pull request {number}: {pull.stderr.strip()}")
    try:
        author = json.loads(pull.stdout)["user"]["login"]
    except (json.JSONDecodeError, KeyError, TypeError) as exc:
        raise RuntimeError(f"cannot read the author of pull request {number}: {exc!r}") from exc
    listed = gh(["api", "--paginate", f"repos/{slug}/pulls/{number}/reviews", "--jq", ".[]"])
    if listed.status != 0:
        raise RuntimeError(f"cannot read the reviews of {number}: {listed.stderr.strip()}")
    try:
        reviews = [json.loads(line) for line in listed.stdout.splitlines() if line.strip()]
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"cannot read the reviews of {number}: {exc}") from exc
    return author, reviews


def main(argv: "list[str] | None" = None, *, gh: GhRunner = run_gh) -> int:
    """Read the pull request and its reviews; exit 0 (may merge), 1 (may not) or 2 (unread)."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--repo-slug", required=True)
    parser.add_argument("--pr", type=int, required=True)
    parser.add_argument("--owner", required=True)
    parser.add_argument("--head-sha", required=True, help="the head the check run attaches to")
    args = parser.parse_args(argv)
    try:
        author, reviews = _read(args.repo_slug, args.pr, gh=gh)
    except RuntimeError as exc:
        print(f"{OWNER_APPROVAL}: {exc}", file=sys.stderr)
        return 2
    decision = decide(author=author, owner=args.owner, head_sha=args.head_sha, reviews=reviews)
    print(decision.reason, file=sys.stdout if decision.ok else sys.stderr)
    return 0 if decision.ok else 1


if __name__ == "__main__":
    sys.exit(main())
