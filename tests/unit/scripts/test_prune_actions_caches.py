"""Pins for scripts/prune_actions_caches.py and its workflow: the caches of closed
pull requests are deleted, and nothing else is."""

import json

import pytest
import yaml

import scripts.prune_actions_caches as pac
import tests._fixtures.fake_gh as fg
from tests._fixtures.paths import CHECKOUT_ROOT

pytestmark = pytest.mark.interpreter_agnostic

SLUG = "owner/name"


def _listing(*rows: "tuple[int, str, int]", page: int = 1) -> fg.GhReply:
    lines = [json.dumps({"id": i, "ref": ref, "size_in_bytes": size}) for i, ref, size in rows]
    return fg.GhReply([f"actions/caches?per_page=100&page={page}"], stdout="\n".join(lines) + "\n")


def _state(number: int, state: str) -> fg.GhReply:
    return fg.GhReply([f"pulls/{number}", ".state"], stdout=f"{state}\n")


def _deleted(cache_id: int, *, status: int = 0, stderr: str = "") -> fg.GhReply:
    return fg.GhReply(["DELETE", f"actions/caches/{cache_id}"], status=status, stderr=stderr)


def _deletes(gh: object) -> "list[str]":
    return [call[-1].rsplit("/", 1)[1] for call in gh.calls if "DELETE" in call]  # type: ignore[attr-defined]


def test_only_the_caches_of_closed_pull_requests_are_deleted() -> None:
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
    outcome = pac.sweep(SLUG, gh=gh)
    assert outcome == pac.Outcome(deleted=2, freed=150, problems=[])
    assert _deletes(gh) == ["1", "2"]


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
    assert pac.main(["--repo-slug", SLUG], gh=gh) == 1
    assert _deletes(gh) == ["1"]
    assert "stopped at the rate limit" in capsys.readouterr().err


def test_a_head_ref_counts_as_the_pull_requests_own() -> None:
    caches = [pac.Cache(1, "refs/pull/7/head", 1), pac.Cache(2, "refs/heads/pull/7/merge", 1)]
    assert pac.by_pull_request(caches) == {7: [caches[0]]}


def test_a_pull_request_that_cannot_be_read_keeps_its_caches_and_is_named() -> None:
    gh = fg.scripted_gh(
        [
            _listing((1, "refs/pull/10/merge", 100)),
            fg.GhReply(["pulls/10"], status=1, stderr="HTTP 502"),
        ]
    )
    outcome = pac.sweep(SLUG, gh=gh)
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
    outcome = pac.sweep(SLUG, gh=gh)
    assert (outcome.deleted, outcome.freed) == (1, 100)
    assert outcome.problems == [
        "cannot delete cache 2 (refs/pull/10/merge): gh: Forbidden (HTTP 403)"
    ]


def test_main_exits_red_when_the_list_cannot_be_read(capsys: pytest.CaptureFixture[str]) -> None:
    gh = fg.scripted_gh([fg.GhReply(["actions/caches"], status=1, stderr="HTTP 401")])
    assert pac.main(["--repo-slug", SLUG], gh=gh) == 1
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
    assert pac.main(["--repo-slug", SLUG], gh=gh) == 1
    assert "::error::cannot read pull request 10" in capsys.readouterr().err


def test_main_reports_what_it_freed(capsys: pytest.CaptureFixture[str]) -> None:
    gh = fg.scripted_gh(
        [_listing((1, "refs/pull/10/merge", 2_500_000_000)), _state(10, "closed"), _deleted(1)]
    )
    assert pac.main(["--repo-slug", SLUG], gh=gh) == 0
    assert "deleted 1 caches of closed pull requests (2.50 GB)" in capsys.readouterr().out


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
    assert pac.main(["--repo-slug", SLUG], gh=gh) == 1
    assert _deletes(gh) == []
