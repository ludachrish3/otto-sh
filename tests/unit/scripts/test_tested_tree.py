"""``main`` skips its CI jobs only for exactly what a pull request's green run tested (#2505)."""

import json
import re
from pathlib import Path

import pytest
import yaml

from scripts import tested_tree
from tests._fixtures.paths import CHECKOUT_ROOT
from tests.unit.scripts._gate_repos import _git, _repo, _write

pytestmark = pytest.mark.interpreter_agnostic

SLUG, REPO = "o/r", Path("checkout")
HEAD, LANDED, BASE, TREE = "a" * 40, "b" * 40, "c" * 40, "d" * 40
URL = "https://example.invalid/runs/7"


RUNS, RED = "actions/workflows/ci.yml/runs", {"conclusion": "failure"}
RELEASES, TAG = "actions/workflows/release.yml/runs", "v1.2.3"
VERSION = {"current_version": "1.2.3", "tag_name": "v{new_version}", "tag_message": ""}


@pytest.fixture(autouse=True)
def _the_landed_commit(monkeypatch):
    monkeypatch.setattr(tested_tree, "bumpversion_at", lambda _repo, _rev: VERSION)
    monkeypatch.setattr(tested_tree, "tree_hash", lambda _repo, _sha: TREE)
    monkeypatch.setattr(tested_tree, "base_ref", lambda _repo, base: {BASE: TAG}[base])


def _pull(landed: str, head: str) -> dict:
    merged = "2026-12-31T09:00:00Z"
    return {
        "merged_at": merged,
        "merge_commit_sha": landed,
        "head": {"sha": head, "ref": "mine", "repo": {"id": 1}},
    }


def _run(number: int = 7, **changes: "str | None") -> dict:
    """A green run of the head, as GitHub lists it."""
    green = {"status": "completed", "conclusion": "success", "html_url": URL}
    when = "2026-12-31T08:00:00Z"
    mine = {"head_branch": "mine", "head_repository": {"id": 1}}
    return {"id": number, "created_at": when, **mine, **green, **changes}


def _github(landed: str = LANDED, base: str = BASE, **changes: object):
    """A GitHub whose pull request, up to date and green, landed as *landed* on *base*."""
    records = {
        f"commits/{landed}/pulls": [_pull(landed, HEAD)],
        f"commits/{base}/pulls": [_pull(base, "e" * 40)],
        f"git/commits/{HEAD}": TREE,
        f"compare/{HEAD}...{landed}": base,
        RUNS: [_run()],
        RELEASES: [{"created_at": "2026-12-30T00:00:00Z"}],
        f"commits/{HEAD}/statuses": [{"context": "local-gate"}],
        **changes,
    }

    def api(endpoint: str, jq: "str | None" = None, *, paginate: bool = False) -> str:
        path, _, query = endpoint.removeprefix(f"repos/{SLUG}/").partition("?")
        if path == RUNS:
            assert f"head_sha={HEAD}&event=pull_request" in query
        if path == RELEASES:
            assert f"branch={TAG}&" in query
        answer = records[path]
        if isinstance(answer, Exception):
            raise answer
        assert paginate == isinstance(answer, list), "a list is read to its end"
        return answer if isinstance(answer, str) else "\n".join(map(json.dumps, answer))

    return api


def test_a_landing_of_exactly_what_the_newest_run_tested_is_found():
    run, base = tested_tree.tested_by(_github(), SLUG, REPO, LANDED)
    assert (run["html_url"], base) == (URL, BASE)


def test_a_run_of_another_pull_request_or_after_the_landing_does_not_count_either_way():
    others = [
        _run(9, head_branch="other", **RED),
        _run(10, head_repository={"id": 2}, **RED),
        _run(11, created_at="2027-01-01T00:00:00Z"),
    ]
    run, _ = tested_tree.tested_by(_github(**{RUNS: [*others, _run(7)]}), SLUG, REPO, LANDED)
    assert run["id"] == 7
    with pytest.raises(tested_tree.NotTestedError, match="no run of its pull request"):
        tested_tree.tested_by(_github(**{RUNS: others}), SLUG, REPO, LANDED)


@pytest.mark.parametrize(
    ("changes", "why"),
    [
        ({f"commits/{LANDED}/pulls": []}, "no pull request landed"),
        ({f"commits/{LANDED}/pulls": [_pull(HEAD, HEAD)]}, "no pull request landed"),
        (
            {f"commits/{LANDED}/pulls": [{**_pull(LANDED, HEAD), "merged_at": None}]},
            "no pull request landed",
        ),
        ({f"git/commits/{HEAD}": "e" * 40}, "not the tree that landed"),
        ({f"commits/{BASE}/pulls": []}, f"no pull request landed {BASE[:12]}"),
        ({RUNS: []}, "no run of its pull request"),
        (
            {RUNS: [{k: v for k, v in _run().items() if k != "html_url"}]},
            "a record cannot be read",
        ),
        ({RUNS: [_run(7), _run(9, **RED)]}, "not green"),
        ({RUNS: [_run(9, conclusion="cancelled"), _run(7)]}, "not green"),
        ({RUNS: [_run(status="in_progress", conclusion=None)]}, "not green"),
        ({RELEASES: [{"created_at": "2026-12-31T08:30:00Z"}]}, f"{TAG} was tagged before"),
        ({RELEASES: []}, f"{TAG} was tagged before"),
        (
            {f"commits/{HEAD}/statuses": [{"context": "local-gate"}, {"context": "bed-local/x"}]},
            "a local result",
        ),
        ({f"commits/{HEAD}/statuses": []}, "not all there"),
    ],
    ids=[
        "a direct push",
        "a commit in the middle of a landing",
        "a pull request that is still open",
        "a branch behind main",
        "a base that no pull request landed",
        "no run",
        "a run without its link",
        "a red run after a green one",
        "a cancelled run after a green one",
        "a run that is not over",
        "a release since",
        "no record of the release",
        "a lane run locally",
        "no status at all",
    ],
)
def test_any_difference_runs_everything(changes, why):
    with pytest.raises(tested_tree.NotTestedError, match=why):
        tested_tree.tested_by(_github(**changes), SLUG, REPO, LANDED)


def test_a_version_that_is_not_tagged_yet_runs_everything(monkeypatch):
    """A release, or a repair of one before its tag: the docs job builds its notes from the tag."""
    due = {**VERSION, "current_version": "1.3.0"}
    monkeypatch.setattr(tested_tree, "bumpversion_at", lambda _repo, rev: {LANDED: due}[rev])
    with pytest.raises(tested_tree.NotTestedError, match=r"v1\.3\.0 is not tagged yet"):
        tested_tree.tested_by(_github(), SLUG, REPO, LANDED)


@pytest.fixture
def push(tmp_path, monkeypatch, capsys):
    """Ask as ``ci.yml`` does, in a checkout of the push; the answer is what reached stdout."""
    repo = _repo(tmp_path)
    _write(repo, "a.txt", "1\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "landed")
    monkeypatch.chdir(repo)
    sha = _git(repo, "rev-parse", "HEAD").strip()

    def ask(before: str = BASE, since: str = BASE, **changes: object) -> "tuple[str, str]":
        api = _github(sha, **changes)
        monkeypatch.setattr(tested_tree, "gh_api", api)
        argv = ["--repo-slug", SLUG, "--before", before, "--since", since]
        assert tested_tree.main(argv) == 0
        said = capsys.readouterr()
        return said.out, said.err

    return ask


def test_the_push_gets_the_run_as_a_step_output(push):
    assert push() == (f"tested_by={URL}\n", "")


@pytest.mark.parametrize(
    ("asked", "why"),
    [
        ({"before": "f" * 40}, "main was at ffffffffffff"),
        ({"since": "f" * 40}, f"no green run of {BASE[:12]} was found"),
        ({RUNS: OSError("HTTP 502")}, "HTTP 502"),
        ({RUNS: ["not an object"]}, "a row is not an object"),
        ({RUNS: [{"id": 7}]}, "head_repository"),
    ],
    ids=[
        "main had moved",
        "main was not green",
        "GitHub refuses",
        "no JSON object",
        "a field is missing",
    ],
)
def test_the_push_gets_nothing_when_something_differs_or_cannot_be_read(push, asked, why):
    out, err = push(**asked)
    assert out == ""
    assert "every job runs: " in err
    assert why in err


# --- the jobs of ci.yml -----------------------------------------------------------------------

JOBS = yaml.safe_load((CHECKOUT_ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
UNTESTED = "needs.gate-admission.outputs.tested_by == ''"
ONLY_PULL_REQUESTS = "github.event_name == 'pull_request'"


def _skipped_when_tested(name: str) -> bool:
    """Whether job *name* is skipped on a push whose code was tested, by GitHub's rules: its own
    condition says so, or it needs a job that is and calls no status function, any of which
    replaces the ``success()`` that GitHub asks of the needs otherwise."""
    job = JOBS[name]
    condition = str(job.get("if", ""))
    if {UNTESTED, ONLY_PULL_REQUESTS} & set(condition.split(" && ")):
        return True
    if re.search(r"\b(always|failure|cancelled|success)\(", condition):
        return False
    return any(map(_skipped_when_tested, job.get("needs", [])))


def test_every_job_is_skipped_together_or_none_is():
    left = {name for name in JOBS if not _skipped_when_tested(name)}
    assert left == {"gate-admission", "report-failure"}


def test_nothing_is_checked_on_a_push_alone():
    """The pull request's run would not have done it, so a skip would lose it for good."""
    for name, job in JOBS.items():
        if name in {"gate-admission", "report-failure"}:
            continue
        for part in (job, *job.get("steps", [])):
            condition = str(part.get("if", "")).removeprefix("${{ ").removesuffix(" }}")
            if ONLY_PULL_REQUESTS not in condition.split(" && "):
                assert not re.search(r"github\.(event|ref)", condition), (name, condition)
