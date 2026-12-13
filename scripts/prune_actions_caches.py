"""Delete the GitHub Actions caches of closed pull requests.

A pull request's run saves its caches under the pull request's own ref
(``refs/pull/<n>/merge``), and only that pull request's later runs can read
them. Once it is merged or closed nothing reads them again, yet they count
against the repository's 10 GB Actions cache until GitHub evicts them a week
after their last use. On 2026-12-13, 4.4 GB of the 10.6 GB in use belonged to
thirteen closed pull requests. ``actions-cache-prune.yml`` runs this daily on
``main``; it can also be run by hand with a token that may write Actions.

A cache is deleted only when its pull request reads as closed. A pull request
that cannot be read keeps its caches, and the run ends red, naming it; so does a
delete that fails for any reason but the cache being gone already. A rate-limit
answer stops the sweep at once, red: every later call would be refused too,
and the next day's sweep finishes the work.

It is stdlib only because CI runs it with the runner's ``python3``.
"""

import argparse
import json
import re
import sys
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))  # run by path, only scripts/ is on sys.path
from scripts.local_gate_status import GhRunner, run_gh  # noqa: E402

_PULL_REF = re.compile(r"^refs/pull/(\d+)/(?:merge|head)$")
"""The refs a pull request's runs save caches under."""


@dataclass(frozen=True)
class Cache:
    """One Actions cache: its id, the ref that saved it, and its size in bytes."""

    id: int
    ref: str
    size: int


@dataclass(frozen=True)
class Outcome:
    """What a sweep did: caches deleted, their bytes, and what it could not do."""

    deleted: int
    freed: int
    problems: "list[str]"


PAGE = 100
"""Caches per listing page, GitHub's most."""


def list_caches(slug: str, *, gh: GhRunner) -> "list[Cache]":
    """Return every Actions cache of *slug*, one ``gh`` call per page.

    Page by page rather than ``--paginate``: each call is bounded by
    ``run_gh``'s timeout, and some 1,400 caches would be fourteen pages in one.
    """
    caches: list[Cache] = []
    page = 1
    while True:
        listed = gh(
            [
                "api",
                f"repos/{slug}/actions/caches?per_page={PAGE}&page={page}",
                "--jq",
                ".actions_caches[] | {id, ref, size_in_bytes}",
            ]
        )
        if listed.status != 0:
            raise RuntimeError(f"cannot list the Actions caches: {listed.stderr.strip()}")
        try:
            rows = [json.loads(line) for line in listed.stdout.splitlines() if line.strip()]
            caches += [Cache(row["id"], row["ref"], row["size_in_bytes"]) for row in rows]
        except (json.JSONDecodeError, KeyError, TypeError) as exc:
            raise RuntimeError(f"cannot read the Actions cache list: {exc!r}") from exc
        if len(rows) < PAGE:
            return caches
        page += 1


def by_pull_request(caches: "list[Cache]") -> "dict[int, list[Cache]]":
    """Group the caches a pull request's runs saved by its number; other refs are left out."""
    grouped: dict[int, list[Cache]] = defaultdict(list)
    for cache in caches:
        match = _PULL_REF.match(cache.ref)
        if match:
            grouped[int(match.group(1))].append(cache)
    return dict(grouped)


class RateLimitedError(RuntimeError):
    """GitHub refused a call for the token's rate limit: every later call would be refused too."""


def _rate_limited(stderr: str) -> bool:
    return "rate limit" in stderr.lower()


def _state(slug: str, number: int, *, gh: GhRunner) -> str:
    """Return pull request *number*'s state (``open`` or ``closed``; a merged one is closed)."""
    read = gh(["api", f"repos/{slug}/pulls/{number}", "--jq", ".state"])
    if read.status != 0 and _rate_limited(read.stderr):
        raise RateLimitedError(f"stopped at the rate limit: {read.stderr.strip()}")
    if read.status != 0:
        raise RuntimeError(f"cannot read pull request {number}: {read.stderr.strip()}")
    return read.stdout.strip()


def _delete(slug: str, cache: Cache, *, gh: GhRunner) -> "str | None":
    """Delete *cache*; return why it could not be, or None (a cache already gone counts)."""
    done = gh(["api", "-X", "DELETE", f"repos/{slug}/actions/caches/{cache.id}"])
    if done.status == 0 or "HTTP 404" in done.stderr:
        return None
    if _rate_limited(done.stderr):
        raise RateLimitedError(f"stopped at the rate limit: {done.stderr.strip()}")
    return f"cannot delete cache {cache.id} ({cache.ref}): {done.stderr.strip()}"


def sweep(slug: str, *, gh: GhRunner) -> Outcome:
    """Delete the caches of every closed pull request of *slug*."""
    deleted = freed = 0
    problems: list[str] = []
    for number, caches in sorted(by_pull_request(list_caches(slug, gh=gh)).items()):
        try:
            state = _state(slug, number, gh=gh)
        except RateLimitedError:
            raise
        except RuntimeError as exc:
            problems.append(f"{exc}; its {len(caches)} caches are kept")
            continue
        if state != "closed":
            continue
        for cache in caches:
            problem = _delete(slug, cache, gh=gh)
            if problem:
                problems.append(problem)
            else:
                deleted += 1
                freed += cache.size
    return Outcome(deleted, freed, problems)


def main(argv: "list[str] | None" = None, *, gh: GhRunner = run_gh) -> int:
    """Sweep the caches of closed pull requests; exit 1 when anything could not be done."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo-slug", required=True, help="owner/name")
    args = parser.parse_args(argv)
    try:
        outcome = sweep(args.repo_slug, gh=gh)
    except RuntimeError as exc:
        print(f"::error::{exc}", file=sys.stderr)
        return 1
    print(
        f"deleted {outcome.deleted} caches of closed pull requests ({outcome.freed / 1e9:.2f} GB)"
    )
    for problem in outcome.problems:
        print(f"::error::{problem}", file=sys.stderr)
    return 1 if outcome.problems else 0


if __name__ == "__main__":
    sys.exit(main())
