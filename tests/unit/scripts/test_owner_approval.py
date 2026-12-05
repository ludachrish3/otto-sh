"""Pins for scripts/owner_approval.py and its workflow: a pull request merges on the
maintainer's approval, and the maintainer's own pull request needs none (#1631)."""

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
    decision = _decide([], author=OWNER)
    assert decision == oa.Decision(True, f"owner-approval: opened by {OWNER}")


def test_anyone_elses_pull_request_waits_for_the_owner():
    assert _decide([]) == oa.Decision(False, f"owner-approval: waiting for {OWNER} to approve")


@pytest.mark.parametrize("author", ["contributor", "dependabot[bot]"])
def test_the_owners_approval_of_the_head_passes_it(author):
    assert _decide([_review("APPROVED")], author=author).ok


def test_an_approval_from_anyone_else_counts_for_nothing():
    decision = _decide([_review("APPROVED", by="contributor"), _review("APPROVED", by="other")])
    assert not decision.ok
    assert "waiting for maintainer" in decision.reason


def test_a_push_after_the_approval_needs_a_new_one():
    decision = _decide([_review("APPROVED", on=OLD)])
    assert not decision.ok
    assert decision.reason == (
        f"owner-approval: {OWNER} approved {OLD[:12]}, not the head {HEAD[:12]};"
        " a new approval is needed"
    )


@pytest.mark.parametrize(
    ("state", "said"), [("CHANGES_REQUESTED", "changes requested"), ("DISMISSED", "dismissed")]
)
def test_a_later_change_request_or_dismissal_takes_the_approval_back(state, said):
    decision = _decide([_review("APPROVED"), _review(state)])
    assert decision == oa.Decision(False, f"owner-approval: {OWNER}'s latest review is {said}")


def test_a_comment_after_the_approval_changes_nothing():
    assert _decide([_review("APPROVED"), _review("COMMENTED")]).ok


def test_a_new_approval_after_a_change_request_passes_it():
    assert _decide([_review("CHANGES_REQUESTED", on=OLD), _review("APPROVED")]).ok


def _gh(*, author: str, reviews: "list[dict]", status: int = 0) -> fg.GhRunner:
    lines = "\n".join(json.dumps(r) for r in reviews)
    pull = {"user": {"login": author}} if author else {"user": None}
    return fg.scripted_gh(
        [
            fg.GhReply(["--paginate", "repos/o/r/pulls/7/reviews", "--jq .[]"], stdout=lines),
            fg.GhReply(["api repos/o/r/pulls/7"], stdout=json.dumps(pull), status=status),
        ]
    )


ARGS = ["--repo-slug", "o/r", "--pr", "7", "--owner", OWNER, "--head-sha", HEAD]


def test_main_passes_an_approved_head_and_fails_an_unapproved_one(capsys):
    assert oa.main(ARGS, gh=_gh(author="contributor", reviews=[_review("APPROVED")])) == 0
    assert capsys.readouterr().out == f"owner-approval: {OWNER} approved {HEAD[:12]}\n"
    assert oa.main(ARGS, gh=_gh(author="contributor", reviews=[])) == 1
    assert capsys.readouterr().err == f"owner-approval: waiting for {OWNER} to approve\n"


def test_main_reports_a_pull_request_it_cannot_read(capsys):
    assert oa.main(ARGS, gh=_gh(author="contributor", reviews=[], status=1)) == 2
    assert capsys.readouterr().err.startswith("owner-approval: cannot read pull request 7")


def test_main_reports_an_author_it_cannot_read(capsys):
    """A deleted account's pull request has a null ``user``: unread (2), not a traceback."""
    assert oa.main(ARGS, gh=_gh(author="", reviews=[])) == 2
    assert capsys.readouterr().err.startswith("owner-approval: cannot read the author of")


def test_main_judges_the_head_the_event_names_not_a_later_one():
    approved_old = _gh(author="contributor", reviews=[_review("APPROVED", on=OLD)])
    assert oa.main([*ARGS[:-1], OLD], gh=approved_old) == 0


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
        "pull_request": {
            "branches": ["main"],
            "types": ["opened", "synchronize", "reopened", "ready_for_review"],
        },
        "pull_request_review": {"types": ["submitted", "edited", "dismissed"]},
    }
    assert WORKFLOW["permissions"] == {}


def test_the_job_is_the_required_context_and_runs_the_script_read_only():
    [(job_id, job)] = WORKFLOW["jobs"].items()
    assert job_id == job["name"] == lgs.OWNER_APPROVAL
    assert job["permissions"] == {"contents": "read", "pull-requests": "read"}
    checkout = next(s for s in job["steps"] if s.get("uses", "").startswith("actions/checkout"))
    assert checkout["with"] == {"persist-credentials": False}
    [run] = [s["run"] for s in job["steps"] if "run" in s]
    assert run.startswith("python3 scripts/owner_approval.py ")
    assert '--owner "${{ github.repository_owner }}"' in run
    assert '--head-sha "${{ github.event.pull_request.head.sha }}"' in run
    assert "|| true" not in run
    required = lgs.required_contexts(CHECKOUT_ROOT / lgs.REQUIRED_CONTEXTS_FILE)
    assert lgs.OWNER_APPROVAL in required
    assert lgs.OWNER_APPROVAL in lgs.EXCLUDED_FROM_VERDICT
