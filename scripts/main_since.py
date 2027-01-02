#!/usr/bin/env python3
"""Since when a CI run on ``main`` counts a file as changed: main's last green commit.

A newer landing cancels the run of an older one (``ci.yml``'s ``concurrency``), so the commit
before a push says nothing about what was tested. A job that chooses what it runs from the
changed files takes them from here, or what a cancelled run would have tested is never tested.

Stdlib only: it runs on the runner's own Python before anything is installed, and
``scripts/ci_failure_report.py``, which has to work when an install is what broke, reads
:func:`last_green` too.
"""

import argparse
import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))
from scripts.local_gate_status import WORKFLOW, gh_api  # noqa: E402 -- path set up above

GhApi = Callable[..., str]
"""``gh_api(endpoint, jq=None, paginate=False)``: the response text, or ``OSError``."""


def git_lines(checkout: Path, *args: str) -> "list[str] | None":
    """Return the output lines of ``git <args>`` in *checkout*, or None when git refused.

    Its own spawn, for the module's reason: the gate's ``run_git`` lives in
    ``scripts.gate_stamp_common``, which needs ``tomli``. Like it, undecodable
    bytes are replaced, so a strange path stops nothing.
    """
    try:
        done = subprocess.run(  # noqa: S603 -- fixed argv, no shell
            ["git", *args],  # noqa: S607
            cwd=checkout,
            capture_output=True,
            text=True,
            errors="replace",
            check=False,
        )
    except OSError:
        return None
    return done.stdout.splitlines() if done.returncode == 0 else None


def last_green(
    gh: GhApi, repo: str, run_id: str, workflow: str, event: str
) -> "dict[str, str] | None":
    """Return the newest green run of *workflow* on ``main`` from before run *run_id*.

    Before, not merely newest: a run started again after a later one went
    green would otherwise name a baseline that is ahead of it. The bound is
    the run's creation time, which a restart keeps; when it cannot be
    read there is no baseline (``None``), never the newest green run, which
    may be a later one.
    """
    try:
        created = gh(f"repos/{repo}/actions/runs/{run_id}", ".created_at").strip()
    except OSError:
        return None
    if not created:
        return None
    # `branch=main` alone also matches a pull request from a fork's own `main`.
    endpoint = (
        f"repos/{repo}/actions/workflows/{workflow}/runs?branch=main&status=success&per_page=1"
        + (f"&event={event}" if event else "")
        + f"&created=%3C{created}"
    )
    try:
        run = json.loads(gh(endpoint, ".workflow_runs[0]"))
        return {"sha": run["head_sha"], "url": run["html_url"], "created": run["created_at"]}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def since(gh: GhApi, checkout: Path, repo: str, run_id: str) -> str:
    """Return since when ``ci.yml``'s run *run_id*, a push to ``main``, counts a file as changed.

    The newest commit before it with a green run. When GitHub does not say, the first commit of
    all: the whole history then counts, which tests more than is needed and never less.
    """
    green = last_green(gh, repo, run_id, WORKFLOW, "push")
    if green and git_lines(checkout, "merge-base", "--is-ancestor", green["sha"], "HEAD") == []:
        return green["sha"]
    print("no green run before this commit was found: the whole history counts", file=sys.stderr)
    first = git_lines(checkout, "rev-list", "--max-parents=0", "HEAD")
    if not first:
        raise SystemExit("git cannot read the history of this checkout")
    return first[-1]


def main(argv: "list[str] | None" = None) -> int:
    """Print ``since=<sha>`` for the push checked out."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", required=True, help="owner/name")
    parser.add_argument("--run-id", required=True)
    args = parser.parse_args(argv)
    print(f"since={since(gh_api, Path.cwd(), args.repo, args.run_id)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
