"""Pins for scripts/prune_actions_caches.py and its workflow: the caches of closed
pull requests and those unread for a week are deleted, and nothing else is."""

import json
from datetime import datetime, timedelta, timezone

import pytest
import yaml

import scripts.prune_actions_caches as pac
import tests._fixtures.fake_gh as fg
from tests._fixtures.paths import CHECKOUT_ROOT

pytestmark = pytest.mark.interpreter_agnostic

SLUG = "owner/name"
NOW = datetime(2026, 12, 28, 12, 0, 0, 500_000, tzinfo=timezone.utc)


def _listing(
    *rows: "tuple[int, str, int]", page: int = 1, unread: "dict[int, timedelta] | None" = None
) -> fg.GhReply:
    """One listing page; every cache was read at NOW, but for the ids in *unread*."""
    lines = []
    for i, ref, size in rows:
        read = NOW - (unread or {}).get(i, timedelta())
        row = {"id": i, "ref": ref, "size_in_bytes": size}
        lines.append(json.dumps(row | {"last_accessed_at": f"{read:%Y-%m-%dT%H:%M:%S.%fZ}"}))
    asked = [
        f"actions/caches?per_page=100&page={page}&sort=created_at&direction=asc",
        "last_accessed_at",
    ]
    return fg.GhReply(asked, stdout="\n".join(lines) + "\n")


def _state(number: int, state: str) -> fg.GhReply:
    return fg.GhReply([f"pulls/{number}", ".state"], stdout=f"{state}\n")


def _deleted(cache_id: int, *, status: int = 0, stderr: str = "") -> fg.GhReply:
    return fg.GhReply(["DELETE", f"actions/caches/{cache_id}"], status=status, stderr=stderr)


def _deletes(gh: object) -> "list[str]":
    return [call[-1].rsplit("/", 1)[1] for call in gh.calls if "DELETE" in call]  # type: ignore[attr-defined]


def _steps(gh: object) -> "list[str]":
    """The calls in order: ``caches`` (a listing page), ``DELETE <id>`` or ``pulls/<n>``."""
    steps = []
    for call in gh.calls:  # type: ignore[attr-defined]
        path = next(part for part in call if part.startswith("repos/")).split("?")[0]
        name = path.removeprefix(f"repos/{SLUG}/").removeprefix("actions/")
        steps.append(name.replace("caches/", "DELETE ") if "DELETE" in call else name)
    return steps


def _sweep(gh: fg.GhRunner) -> pac.Outcome:
    return pac.sweep(SLUG, gh=gh, now=NOW)


def test_of_the_caches_in_use_only_those_of_closed_pull_requests_are_deleted() -> None:
    gh = fg.scripted_gh(
        [
            _listing(
                (1, "refs/pull/10/merge", 100),
                (2, "refs/pull/10/merge", 50),
                (3, "refs/pull/11/merge", 70),
                (4, "refs/heads/main", 900),
                (5, "refs/tags/v1.0.0", 900),
            ),
            _state(10, "closed"),
            _state(11, "open"),
            _deleted(1),
            _deleted(2),
        ]
    )
    outcome = _sweep(gh)
    assert outcome == pac.Outcome(deleted=2, freed=150, problems=[])
    assert _deletes(gh) == ["1", "2"]


def test_a_cache_unread_for_more_than_a_week_is_deleted_whatever_its_ref() -> None:
    week, moment = timedelta(days=7), timedelta(microseconds=1)
    gh = fg.scripted_gh(
        [
            _listing(
                (1, "refs/heads/main", 100),
                (2, "refs/heads/main", 900),
                (3, "refs/pull/11/merge", 50),
                (4, "refs/pull/11/merge", 900),
                (5, "refs/pull/12/merge", 20),
                unread={1: week + moment, 2: week, 3: week + moment, 4: week - moment, 5: 2 * week},
            ),
            _deleted(1),
            _deleted(3),
            _deleted(5),
            _state(11, "open"),
        ]
    )
    outcome = _sweep(gh)
    assert outcome == pac.Outcome(deleted=3, freed=170, problems=[], idle=3)
    # Pull request 11 also has a cache in use, so its state is read; 12 has none left.
    assert _steps(gh) == ["caches", "DELETE 1", "DELETE 3", "DELETE 5", "pulls/11"]


def test_nothing_is_deleted_when_a_later_page_cannot_be_listed() -> None:
    full = [(i, "refs/heads/main", 1) for i in range(1, pac.PAGE + 1)]
    gh = fg.scripted_gh(
        [
            _listing(*full, unread={1: timedelta(days=30)}),
            fg.GhReply(["page=2"], status=1, stderr="HTTP 502"),
        ]
    )
    with pytest.raises(RuntimeError, match="cannot list the Actions caches"):
        _sweep(gh)
    assert _steps(gh) == ["caches", "caches"]


@pytest.mark.parametrize(
    "limited",
    ["gh: API rate limit exceeded (HTTP 403)", "gh: Too Many Requests (HTTP 429)"],
)
def test_a_rate_limit_on_an_unread_cache_is_the_last_call(limited: str) -> None:
    old = timedelta(days=30)
    gh = fg.scripted_gh(
        [
            _listing(
                (1, "refs/heads/main", 1),
                (2, "refs/heads/main", 1),
                (3, "refs/pull/10/merge", 1),
                unread={1: old, 2: old},
            ),
            _deleted(1, status=1, stderr=limited),
        ]
    )
    with pytest.raises(pac.RateLimitedError):
        _sweep(gh)
    assert _steps(gh) == ["caches", "DELETE 1"]


def test_a_cache_listed_on_two_pages_counts_once() -> None:
    full = [(i, "refs/heads/main", 1) for i in range(1, pac.PAGE + 1)]
    old = {pac.PAGE: timedelta(days=30)}
    gh = fg.scripted_gh(
        [
            _listing(*full, unread=old),
            _listing((pac.PAGE, "refs/heads/main", 1), page=2, unread=old),
            _deleted(pac.PAGE),
        ]
    )
    assert _sweep(gh) == pac.Outcome(deleted=1, freed=1, problems=[], idle=1)


def test_the_last_read_is_taken_with_any_length_of_fraction() -> None:
    for fraction, microsecond in (("", 0), (".6", 600_000), (".6785971", 678_597)):
        text = f"2026-12-28T15:26:44{fraction}Z"
        row = {"id": 1, "ref": "refs/heads/main", "size_in_bytes": 1, "last_accessed_at": text}
        gh = fg.scripted_gh([fg.GhReply(["page=1"], stdout=json.dumps(row) + "\n")])
        (cache,) = pac.list_caches(SLUG, gh=gh)
        assert cache.last_read == datetime(
            2026, 12, 28, 15, 26, 44, microsecond, tzinfo=timezone.utc
        )


@pytest.mark.parametrize("text", ["never", None])
def test_a_last_read_that_is_no_time_is_refused(text: "str | None") -> None:
    row = {"id": 1, "ref": "refs/heads/main", "size_in_bytes": 1, "last_accessed_at": text}
    gh = fg.scripted_gh([fg.GhReply(["page=1"], stdout=json.dumps(row) + "\n")])
    with pytest.raises(RuntimeError, match="cannot read the Actions cache list"):
        pac.list_caches(SLUG, gh=gh)


def test_every_page_of_the_listing_is_read_one_call_each() -> None:
    full = [(i, "refs/heads/main", 1) for i in range(pac.PAGE)]
    gh = fg.scripted_gh([_listing(*full), _listing((500, "refs/pull/3/merge", 1), page=2)])
    caches = pac.list_caches(SLUG, gh=gh)
    assert [c.id for c in caches] == [*range(pac.PAGE), 500]
    assert len(gh.calls) == 2  # type: ignore[attr-defined]
    assert all("--paginate" not in call for call in gh.calls)  # type: ignore[attr-defined]


def test_a_full_last_page_asks_for_one_more_which_is_empty() -> None:
    full = [(i, "refs/heads/main", 1) for i in range(pac.PAGE)]
    gh = fg.scripted_gh([_listing(*full), fg.GhReply(["page=2"], stdout="")])
    assert len(pac.list_caches(SLUG, gh=gh)) == pac.PAGE


def test_a_malformed_listing_is_refused() -> None:
    gh = fg.scripted_gh([fg.GhReply(["page=1"], stdout='{"id": 1}\n')])
    with pytest.raises(RuntimeError, match="cannot read the Actions cache list"):
        pac.list_caches(SLUG, gh=gh)


def test_a_rate_limit_stops_the_sweep_at_once(capsys: pytest.CaptureFixture[str]) -> None:
    limited = "gh: API rate limit exceeded for installation (HTTP 403)"
    gh = fg.scripted_gh(
        [
            _listing((1, "refs/pull/10/merge", 1), (2, "refs/pull/11/merge", 1)),
            _state(10, "closed"),
            _deleted(1, status=1, stderr=limited),
            _state(11, "closed"),
            _deleted(2),
        ]
    )
    assert pac.main(["--repo-slug", SLUG], gh=gh, now=NOW) == 1
    assert _deletes(gh) == ["1"]
    assert "stopped at the rate limit" in capsys.readouterr().err


def test_a_head_ref_counts_as_the_pull_requests_own() -> None:
    caches = [
        pac.Cache(1, "refs/pull/7/head", 1, NOW),
        pac.Cache(2, "refs/heads/pull/7/merge", 1, NOW),
    ]
    assert pac.by_pull_request(caches) == {7: [caches[0]]}


def test_a_pull_request_that_cannot_be_read_keeps_its_caches_and_is_named() -> None:
    gh = fg.scripted_gh(
        [
            _listing((1, "refs/pull/10/merge", 100)),
            fg.GhReply(["pulls/10"], status=1, stderr="HTTP 502"),
        ]
    )
    outcome = _sweep(gh)
    assert outcome.deleted == 0
    assert _deletes(gh) == []
    assert outcome.problems == ["cannot read pull request 10: HTTP 502; its 1 caches are kept"]


def test_a_cache_already_gone_counts_as_deleted_and_any_other_failure_is_named() -> None:
    gh = fg.scripted_gh(
        [
            _listing((1, "refs/pull/10/merge", 100), (2, "refs/pull/10/merge", 50)),
            _state(10, "closed"),
            _deleted(1, status=1, stderr="gh: Not Found (HTTP 404)"),
            _deleted(2, status=1, stderr="gh: Forbidden (HTTP 403)"),
        ]
    )
    outcome = _sweep(gh)
    assert (outcome.deleted, outcome.freed) == (1, 100)
    assert outcome.problems == [
        "cannot delete cache 2 (refs/pull/10/merge): gh: Forbidden (HTTP 403)"
    ]


def test_main_exits_red_when_the_list_cannot_be_read(capsys: pytest.CaptureFixture[str]) -> None:
    gh = fg.scripted_gh([fg.GhReply(["actions/caches"], status=1, stderr="HTTP 401")])
    assert pac.main(["--repo-slug", SLUG], gh=gh, now=NOW) == 1
    assert "cannot list the Actions caches: HTTP 401" in capsys.readouterr().err


def test_main_exits_red_when_a_pull_request_keeps_its_caches(
    capsys: pytest.CaptureFixture[str],
) -> None:
    gh = fg.scripted_gh(
        [
            _listing((1, "refs/pull/10/merge", 100)),
            fg.GhReply(["pulls/10"], status=1, stderr="HTTP 502"),
        ]
    )
    assert pac.main(["--repo-slug", SLUG], gh=gh, now=NOW) == 1
    assert "::error::cannot read pull request 10" in capsys.readouterr().err


def test_main_reports_what_it_freed(capsys: pytest.CaptureFixture[str]) -> None:
    gh = fg.scripted_gh(
        [
            _listing(
                (1, "refs/pull/10/merge", 2_000_000_000),
                (2, "refs/heads/main", 500_000_000),
                unread={2: timedelta(days=8)},
            ),
            _state(10, "closed"),
            _deleted(1),
            _deleted(2),
        ]
    )
    assert pac.main(["--repo-slug", SLUG], gh=gh, now=NOW) == 0
    assert (
        "deleted 2 caches (2.50 GB): 1 unread for 7 days, 1 of closed pull requests"
        in capsys.readouterr().out
    )


def test_the_workflow_runs_the_sweep_daily_on_main_with_a_token_that_may_delete() -> None:
    doc = yaml.safe_load(
        (CHECKOUT_ROOT / ".github" / "workflows" / "actions-cache-prune.yml").read_text()
    )
    triggers = doc[True]  # PyYAML reads the bare key `on` as True
    assert set(triggers) == {"schedule", "workflow_dispatch"}
    assert doc["permissions"] == {}
    (job,) = doc["jobs"].values()
    assert job["permissions"] == {"actions": "write", "contents": "read", "pull-requests": "read"}
    checkout, prune = job["steps"]
    assert checkout["with"] == {"persist-credentials": False}
    assert prune["env"] == {"GH_TOKEN": "${{ github.token }}"}
    run = prune["run"]
    assert run == 'python3 scripts/prune_actions_caches.py --repo-slug "$GITHUB_REPOSITORY"'


def test_a_rate_limit_on_reading_a_pull_request_stops_the_sweep_too() -> None:
    gh = fg.scripted_gh(
        [
            _listing((1, "refs/pull/10/merge", 1), (2, "refs/pull/11/merge", 1)),
            fg.GhReply(["pulls/10"], status=1, stderr="API rate limit exceeded (HTTP 403)"),
            _state(11, "closed"),
            _deleted(2),
        ]
    )
    assert pac.main(["--repo-slug", SLUG], gh=gh, now=NOW) == 1
    assert _deletes(gh) == []
