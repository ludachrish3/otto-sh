"""Whether a pull request's CI run already tested exactly what landed, so ``main`` need not again.

``ci.yml`` asks first on every push to ``main`` (job ``gate-admission``) and skips every other job
when there is such a run and the commit before the push is green too. All or nothing: whatever
differs, or cannot be read, runs every job.
The release asks the same question about a run that skipped its jobs
(``release_record.read_verdict``).

The answer comes from git and from GitHub's own records of the landing. Nothing a pull request's
run says about itself counts, for that run executes the pull request's code.
"""

import argparse
import sys
from collections.abc import Callable
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))  # run by path, only scripts/ is on sys.path
from scripts.gate_stamp_common import GateError, _git, bumpversion_at, tag_for, tree_hash  # noqa: E402 -- path set up above
from scripts.import_budget_delta import MeasureError, base_ref  # noqa: E402
from scripts.local_gate_status import (  # noqa: E402
    CONTEXT,
    LANE_CONTEXT_PREFIX,
    WORKFLOW,
    gh_api,
    gh_rows,
)


class NotTestedError(Exception):
    """No pull request run tested exactly this; the message says what differs."""


def _landing(api: "Callable[..., str]", slug: str, sha: str) -> dict:
    """Return the pull request whose merge made *sha* the tip of ``main``."""
    for pull in gh_rows(api, f"repos/{slug}/commits/{sha}/pulls?per_page=100", ".[]"):
        if pull["merged_at"] and pull["merge_commit_sha"] == sha:
            return pull
    raise NotTestedError(f"no pull request landed {sha[:12]}")


def _runs(api: "Callable[..., str]", slug: str, workflow: str, query: str) -> "list[dict]":
    """Return the runs of *workflow* that *query* selects."""
    endpoint = f"repos/{slug}/actions/workflows/{workflow}/runs?{query}&per_page=100"
    return gh_rows(api, endpoint, ".workflow_runs[]")


def tested_by(api: "Callable[..., str]", slug: str, repo: Path, sha: str) -> "tuple[dict, str]":
    """Return the run that tested the landing of *sha* (a commit of *repo*), and its base.

    The base is the commit ``main`` was at before the landing. What makes the two runs equal:

    - the head has the tree that landed and contains the base, so the run tested that tree and
      took its choices from the same range. GitHub makes the commit that lands at the moment of
      the merge, so a head that contains the base was pushed after ``main`` had reached it;
    - the newest run of that pull request before it landed is green: neither an older green one
      nor another pull request's counts;
    - the last release, which the import budget is measured against, was tagged before that run;
    - its version is that release: the tag of a new one follows the landing of its commit, and
      changes what the docs job builds;
    - no bed lane has a local result, which a push to ``main`` does not accept.

    Each is shown by a record that is there: an answer that is empty never counts as proof.
    Raises :class:`NotTestedError` when one does not hold or a record cannot be read, and
    ``OSError`` when GitHub refuses.
    """
    try:
        return _proof(api, slug, repo, sha)
    except (MeasureError, GateError, KeyError, TypeError) as exc:
        raise NotTestedError(f"a record cannot be read: {exc!r}") from exc


def _proof(api: "Callable[..., str]", slug: str, repo: Path, sha: str) -> "tuple[dict, str]":
    """Return :func:`tested_by`'s answer, with every reader's own errors."""
    pull = _landing(api, slug, sha)
    head, source = pull["head"]["sha"], (pull["head"]["repo"]["id"], pull["head"]["ref"])
    if api(f"repos/{slug}/git/commits/{head}", ".tree.sha").strip() != tree_hash(repo, sha):
        raise NotTestedError(f"the head {head[:12]} is not the tree that landed")
    base = api(f"repos/{slug}/compare/{head}...{sha}", ".merge_base_commit.sha").strip()
    _landing(api, slug, base)

    # Times are GitHub's own, in one format that sorts by time.
    runs = [
        run
        for run in _runs(api, slug, WORKFLOW, f"head_sha={head}&event=pull_request")
        if (run["head_repository"]["id"], run["head_branch"]) == source
        and run["created_at"] < pull["merged_at"]
    ]
    if not runs:
        raise NotTestedError(f"no run of its pull request tested {head[:12]}")
    run = max(runs, key=lambda row: row["id"])
    if (run["status"], run["conclusion"]) != ("completed", "success"):
        raise NotTestedError(f"the newest run of {head[:12]} is not green: {run['html_url']}")

    tag, config = base_ref(repo, base), bumpversion_at(repo, sha)
    if tag != (due := tag_for(config, config["current_version"])[0]):
        raise NotTestedError(f"{due} is not tagged yet, and its tag changes what the docs build")
    tagged = [row["created_at"] for row in _runs(api, slug, "release.yml", f"branch={tag}")]
    if not tagged or min(tagged) >= run["created_at"]:
        raise NotTestedError(f"nothing shows that {tag} was tagged before {run['html_url']}")

    statuses = gh_rows(api, f"repos/{slug}/commits/{head}/statuses?per_page=100", ".[]")
    contexts = {status["context"] for status in statuses}
    if CONTEXT not in contexts:  # every head that lands has it
        raise NotTestedError(f"the statuses of {head[:12]} are not all there")
    if local := sorted(c for c in contexts if c.startswith(LANE_CONTEXT_PREFIX)):
        raise NotTestedError(f"a bed lane has a local result: {', '.join(local)}")
    return {"id": run["id"], "html_url": run["html_url"]}, base


def main(argv: "list[str] | None" = None) -> int:
    """Print ``tested_by=<url>`` for the push checked out, or nothing when every job has to run."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo-slug", required=True)
    parser.add_argument("--before", required=True, help="the commit main was at before the push")
    parser.add_argument("--since", required=True, help="main's last green commit (main_since.py)")
    args = parser.parse_args(argv)
    try:
        repo = Path.cwd()
        sha = _git(repo, "rev-parse", "HEAD").strip()
        run, base = tested_by(gh_api, args.repo_slug, repo, sha)
    except (NotTestedError, OSError) as exc:
        print(f"every job runs: {exc}", file=sys.stderr)
        return 0
    if base != args.before:
        print(f"every job runs: main was at {args.before[:12]}, not {base[:12]}", file=sys.stderr)
    elif base != args.since:  # its run may not have tested what it changed
        print(f"every job runs: no green run of {base[:12]} was found", file=sys.stderr)
    else:
        print(f"tested_by={run['html_url']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
