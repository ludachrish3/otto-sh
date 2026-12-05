"""Pins for scripts/owner_approval.py and its workflow: a pull request merges on the
maintainer's approval, and the maintainer's own pull request needs none (#1631).

The verdict is a commit status, so a pull request still waiting for the
maintainer reads as ``pending``, never as a failure."""

import json
import subprocess
import sys

import pytest
import yaml

import scripts.local_gate_status as lgs
import scripts.owner_approval as oa
import tests._fixtures.fake_gh as fg
from tests._fixtures.paths import CHECKOUT_ROOT

pytestmark = pytest.mark.interpreter_agnostic

OWNER = "maintainer"
HEAD = "a" * 40
OLD = "b" * 40


def _review(state: str, *, by: str = OWNER, on: str = HEAD) -> dict:
    return {"user": {"login": by}, "state": state, "commit_id": on}


def _decide(reviews: "list[dict]", *, author: str = "contributor") -> oa.Decision:
    return oa.decide(author=author, owner=OWNER, head_sha=HEAD, reviews=reviews)


def test_the_owners_own_pull_request_passes_without_any_review():
    assert _decide([], author=OWNER) == oa.Decision(oa.SUCCESS, f"opened by {OWNER}")


@pytest.mark.parametrize("author", ["contributor", "dependabot[bot]"])
def test_anyone_elses_pull_request_waits_for_the_owner_and_does_not_fail(author):
    assert _decide([], author=author) == oa.Decision(oa.PENDING, f"waiting for {OWNER} to approve")


@pytest.mark.parametrize("author", ["contributor", "dependabot[bot]"])
def test_the_owners_approval_of_the_head_passes_it(author):
    decision = _decide([_review("APPROVED")], author=author)
    assert decision == oa.Decision(oa.SUCCESS, f"{OWNER} approved {HEAD[:12]}")


def test_an_approval_from_anyone_else_counts_for_nothing():
    decision = _decide([_review("APPROVED", by="contributor"), _review("APPROVED", by="other")])
    assert decision.state == oa.PENDING
    assert "waiting for maintainer" in decision.reason


def test_a_push_after_the_approval_waits_for_a_new_one():
    decision = _decide([_review("APPROVED", on=OLD)])
    assert decision == oa.Decision(
        oa.PENDING,
        f"{OWNER} approved {OLD[:12]}, not the head {HEAD[:12]}; waiting for a new approval",
    )


def test_a_change_request_after_the_approval_is_the_one_failure():
    decision = _decide([_review("APPROVED"), _review("CHANGES_REQUESTED")])
    assert decision == oa.Decision(oa.FAILURE, f"{OWNER} requested changes")


def test_a_dismissed_approval_waits_again():
    """GitHub turns the dismissed review itself to DISMISSED; it appends nothing."""
    decision = _decide([_review("DISMISSED")])
    assert decision == oa.Decision(
        oa.PENDING, f"{OWNER}'s review was dismissed; waiting for a new approval"
    )


def test_a_comment_after_the_approval_changes_nothing():
    assert _decide([_review("APPROVED"), _review("COMMENTED")]).state == oa.SUCCESS


def test_a_new_approval_after_a_change_request_passes_it():
    assert _decide([_review("CHANGES_REQUESTED", on=OLD), _review("APPROVED")]).state == oa.SUCCESS


def test_every_description_fits_githubs_limit():
    """The longest one names two 12-character shas and a long login."""
    owner = "o" * 39  # GitHub's longest login
    decision = oa.decide(
        author="x", owner=owner, head_sha=HEAD, reviews=[_review("APPROVED", by=owner, on=OLD)]
    )
    assert len(decision.reason) <= oa.DESCRIPTION_LIMIT


def _gh(
    *,
    author: str,
    reviews: "list[dict]",
    head: str = HEAD,
    status: int = 0,
    post_status: int = 0,
) -> fg.GhRunner:
    lines = "\n".join(json.dumps(r) for r in reviews)
    pull = {"user": {"login": author} if author else None, "head": {"sha": head}}
    return fg.scripted_gh(
        [
            fg.GhReply(["--paginate", "repos/o/r/pulls/7/reviews", "--jq .[]"], stdout=lines),
            fg.GhReply(["api repos/o/r/pulls/7"], stdout=json.dumps(pull), status=status),
            fg.GhReply(["api -X POST repos/o/r/statuses/"], status=post_status, stderr="HTTP 403"),
        ]
    )


ARGS = ["--repo-slug", "o/r", "--pr", "7", "--owner", OWNER]


def _posted(gh: fg.GhRunner) -> "list[str]":
    [post] = [argv for argv in gh.calls if "POST" in argv]  # type: ignore[attr-defined]
    return post


def test_main_posts_an_approved_head_as_success(capsys):
    gh = _gh(author="contributor", reviews=[_review("APPROVED")])
    assert oa.main(ARGS, gh=gh) == 0
    post = _posted(gh)
    assert f"repos/o/r/statuses/{HEAD}" in post
    assert "state=success" in post
    assert f"context={lgs.OWNER_APPROVAL}" in post
    assert f"description={OWNER} approved {HEAD[:12]}" in post
    assert capsys.readouterr().out == f"owner-approval: success: {OWNER} approved {HEAD[:12]}\n"


def test_main_posts_a_waiting_head_as_pending_and_the_job_stays_green():
    gh = _gh(author="dependabot[bot]", reviews=[])
    assert oa.main(ARGS, gh=gh) == 0
    assert "state=pending" in _posted(gh)


def test_main_posts_a_change_request_as_failure_and_the_job_stays_green():
    gh = _gh(author="contributor", reviews=[_review("CHANGES_REQUESTED")])
    assert oa.main(ARGS, gh=gh) == 0
    assert "state=failure" in _posted(gh)


def test_main_cuts_the_description_to_githubs_limit():
    long_owner = "o" * 200
    gh = _gh(author="contributor", reviews=[])
    assert oa.main([*ARGS[:-1], long_owner], gh=gh) == 0
    [description] = [a for a in _posted(gh) if a.startswith("description=")]
    assert len(description) == len("description=") + oa.DESCRIPTION_LIMIT


def test_main_links_the_status_to_the_run():
    gh = _gh(author="contributor", reviews=[])
    assert oa.main([*ARGS, "--target-url", "https://run/1"], gh=gh) == 0
    assert "target_url=https://run/1" in _posted(gh)


def test_main_fails_the_job_when_it_cannot_post(capsys):
    """A review on a fork's pull request runs with a token that cannot write a status."""
    assert oa.main(ARGS, gh=_gh(author="contributor", reviews=[], post_status=1)) == 2
    assert (
        capsys.readouterr().err
        == f"owner-approval: cannot post the status on {HEAD[:12]}: HTTP 403\n"
    )


def test_main_reports_a_pull_request_it_cannot_read(capsys):
    gh = _gh(author="contributor", reviews=[], status=1)
    assert oa.main(ARGS, gh=gh) == 2
    assert capsys.readouterr().err.startswith("owner-approval: cannot read pull request 7")
    assert not [argv for argv in gh.calls if "POST" in argv]  # type: ignore[attr-defined]


def test_main_reports_an_author_it_cannot_read(capsys):
    """A deleted account's pull request has a null ``user``: unread (2), not a traceback."""
    assert oa.main(ARGS, gh=_gh(author="", reviews=[])) == 2
    assert capsys.readouterr().err.startswith("owner-approval: cannot read the author and head of")


def test_main_judges_and_stamps_the_live_head_not_an_older_one():
    """A run whose event named an older head still leaves the newest head stamped."""
    gh = _gh(author="contributor", reviews=[_review("APPROVED", on=OLD)], head=HEAD)
    assert oa.main(ARGS, gh=gh) == 0
    post = _posted(gh)
    assert f"repos/o/r/statuses/{HEAD}" in post
    assert "state=pending" in post


def test_the_script_runs_by_path_on_the_stdlib():
    """CI runs ``python3 scripts/owner_approval.py``: only ``scripts/`` is on ``sys.path``."""
    done = subprocess.run(
        [sys.executable, "-I", "scripts/owner_approval.py", "--help"],
        cwd=CHECKOUT_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert "owner-approval" in done.stdout


WORKFLOW = yaml.safe_load((CHECKOUT_ROOT / ".github/workflows/owner-approval.yml").read_text())


def test_the_workflow_reruns_on_every_event_that_changes_the_answer():
    # PyYAML reads the bare `on:` key as True
    assert WORKFLOW[True] == {
        "pull_request_target": {
            "branches": ["main"],
            "types": ["opened", "synchronize", "reopened", "ready_for_review"],
        },
        "pull_request_review": {"types": ["submitted", "edited", "dismissed"]},
    }
    assert WORKFLOW["permissions"] == {}


def test_runs_share_one_group_per_pull_request_and_the_last_one_wins():
    """Safe because every run re-reads the live head and reviews before posting."""
    assert WORKFLOW["concurrency"] == {
        "group": "owner-approval-${{ github.event.pull_request.number }}",
        "cancel-in-progress": True,
    }


def test_the_job_posts_the_status_from_mains_script_and_never_checks_out_the_pull_request():
    """``pull_request_target`` holds a writing token: only main's code may run under it."""
    [(_job_id, job)] = WORKFLOW["jobs"].items()
    # The job's own check run must not claim the context the status uses.
    assert job["name"] != lgs.OWNER_APPROVAL
    assert job["permissions"] == {"contents": "read", "pull-requests": "read", "statuses": "write"}
    checkouts = [s for s in job["steps"] if s.get("uses", "").startswith("actions/checkout")]
    assert [c["with"] for c in checkouts] == [
        {"ref": "${{ github.event.repository.default_branch }}", "persist-credentials": False}
    ]
    [step] = [s for s in job["steps"] if "run" in s]
    run = step["run"]
    assert run.startswith("python3 scripts/owner_approval.py ")
    assert "${{" not in run  # event fields reach the shell through env only
    assert step["env"]["OWNER"] == "${{ github.repository_owner }}"
    assert step["env"]["PR_NUMBER"] == "${{ github.event.pull_request.number }}"
    assert '--pr "$PR_NUMBER"' in run
    assert "--head-sha" not in run  # the script stamps the live head
    assert "|| true" not in run
    required = lgs.required_contexts(CHECKOUT_ROOT / lgs.REQUIRED_CONTEXTS_FILE)
    assert lgs.OWNER_APPROVAL in required
    assert lgs.OWNER_APPROVAL in lgs.EXCLUDED_FROM_VERDICT
