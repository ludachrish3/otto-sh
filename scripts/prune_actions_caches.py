"""Delete the GitHub Actions caches of closed pull requests, and those unread for a week.

A pull request's run saves its caches under the pull request's own ref
(``refs/pull/<n>/merge``), and only that pull request's later runs can read
them. Once it is merged or closed nothing reads them again, yet they count
against the repository's 10 GB Actions cache. On 2026-12-13, 4.4 GB of the
10.6 GB in use belonged to thirteen closed pull requests.

``main``'s own caches fall out of use too: each change of ``uv.lock`` saves a
new set of uv's package cache, and the old one is rarely wanted again. GitHub
documents that it evicts a cache a week after its last use, but on 2026-12-28,
1020 of 1359 caches (4.1 GB) had gone unread for longer, the oldest for 17
days. So a cache no run has read for :data:`IDLE_LIMIT` is deleted whatever its
ref; a run that wants it again downloads or builds it again.

``actions-cache-prune.yml`` runs this daily on ``main``; it can also be run by
hand with a token that may write Actions.

A cache read within the limit is deleted only when its pull request reads as
closed. A pull request that cannot be read keeps those caches, and the run
ends red, naming it; so does a delete that fails for any reason but the cache
being gone already. A rate-limit answer stops the sweep at once, red: every
later call would be refused too, and the next sweeps carry on from there.

It is stdlib only because CI runs it with the runner's ``python3``.
"""

import argparse
import json
import re
import sys
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))  # run by path, only scripts/ is on sys.path
from scripts.local_gate_status import GhRunner, run_gh  # noqa: E402

_PULL_REF = re.compile(r"^refs/pull/(\d+)/(?:merge|head)$")
"""The refs a pull request's runs save caches under."""


@dataclass(frozen=True)
class Cache:
    """One Actions cache: its id, the ref that saved it, its size in bytes, and its last read."""

    id: int
    ref: str
    size: int
    last_read: datetime


@dataclass(frozen=True)
class Outcome:
    """What a sweep did: caches deleted, their bytes, and what it could not do.

    ``idle`` counts those of ``deleted`` that went for being unread, not for a closed pull request.
    """

    deleted: int
    freed: int
    problems: "list[str]"
    idle: int = 0


IDLE_LIMIT = timedelta(days=7)
"""How long a cache may go unread: what GitHub documents for its own eviction."""


PAGE = 100
"""Caches per listing page, GitHub's most."""


def _utc(text: str) -> datetime:
    """Read GitHub's ``2026-12-28T15:26:44.678597Z``, with any length of fraction or none.

    ``fromisoformat`` takes neither the ``Z`` nor every length of fraction before Python 3.11.
    """
    seconds, _, fraction = text.removesuffix("Z").partition(".")
    return datetime.strptime(f"{seconds}.{fraction[:6] or 0}+0000", "%Y-%m-%dT%H:%M:%S.%f%z")


def list_caches(slug: str, *, gh: GhRunner) -> "list[Cache]":
    """Return every Actions cache of *slug*, one ``gh`` call per page.

    Page by page rather than ``--paginate``: each call is bounded by
    ``run_gh``'s timeout, and some 1,400 caches would be fourteen pages in one.
    Sorted by creation time: GitHub's default order is by last read, so a run
    that reads a cache between two pages would move it, and an entry could be
    skipped or repeated. A cache that is listed twice anyway counts once.
    """
    caches: dict[int, Cache] = {}
    page = 1
    while True:
        query = f"per_page={PAGE}&page={page}&sort=created_at&direction=asc"
        listed = gh(
            [
                "api",
                f"repos/{slug}/actions/caches?{query}",
                "--jq",
                ".actions_caches[] | {id, ref, size_in_bytes, last_accessed_at}",
            ]
        )
        if listed.status != 0:
            raise RuntimeError(f"cannot list the Actions caches: {listed.stderr.strip()}")
        try:
            rows = [json.loads(line) for line in listed.stdout.splitlines() if line.strip()]
            for row in rows:
                read = _utc(row["last_accessed_at"])
                caches[row["id"]] = Cache(row["id"], row["ref"], row["size_in_bytes"], read)
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise RuntimeError(f"cannot read the Actions cache list: {exc!r}") from exc
        if len(rows) < PAGE:
            return list(caches.values())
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
    return "rate limit" in stderr.lower() or "HTTP 429" in stderr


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


def _unwanted(
    slug: str, caches: "list[Cache]", problems: "list[str]", *, gh: GhRunner, now: datetime
) -> "Iterator[tuple[Cache, bool]]":
    """Yield each cache to delete, and whether for being unread; add what could not be read.

    The unread ones come first: a pull request with no other cache needs no call.
    """
    in_use: list[Cache] = []
    for cache in caches:
        if now - cache.last_read > IDLE_LIMIT:
            yield cache, True
        else:
            in_use.append(cache)
    for number, saved in sorted(by_pull_request(in_use).items()):
        try:
            state = _state(slug, number, gh=gh)
        except RateLimitedError:
            raise
        except RuntimeError as exc:
            problems.append(f"{exc}; its {len(saved)} caches are kept")
            continue
        if state == "closed":
            yield from ((cache, False) for cache in saved)


def sweep(slug: str, *, gh: GhRunner, now: datetime) -> Outcome:
    """Delete *slug*'s caches unread for :data:`IDLE_LIMIT` and those of closed pull requests."""
    deleted = freed = idle = 0
    problems: list[str] = []
    listed = list_caches(slug, gh=gh)
    for cache, unread in _unwanted(slug, listed, problems, gh=gh, now=now):
        problem = _delete(slug, cache, gh=gh)
        if problem:
            problems.append(problem)
        else:
            deleted += 1
            freed += cache.size
            idle += unread
    return Outcome(deleted, freed, problems, idle)


def main(
    argv: "list[str] | None" = None, *, gh: GhRunner = run_gh, now: "datetime | None" = None
) -> int:
    """Sweep the unread and closed pull requests' caches; exit 1 if any could not be done."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo-slug", required=True, help="owner/name")
    args = parser.parse_args(argv)
    try:
        outcome = sweep(args.repo_slug, gh=gh, now=now or datetime.now(timezone.utc))
    except RuntimeError as exc:
        print(f"::error::{exc}", file=sys.stderr)
        return 1
    print(
        f"deleted {outcome.deleted} caches ({outcome.freed / 1e9:.2f} GB): "
        f"{outcome.idle} unread for {IDLE_LIMIT.days} days, "
        f"{outcome.deleted - outcome.idle} of closed pull requests"
    )
    for problem in outcome.problems:
        print(f"::error::{problem}", file=sys.stderr)
    return 1 if outcome.problems else 0


if __name__ == "__main__":
    sys.exit(main())
