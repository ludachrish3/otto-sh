"""Since when a run on ``main`` counts a file as changed (#2583)."""

import json

import pytest

from scripts import main_since
from scripts.local_gate_status import WORKFLOW
from tests._fixtures.gitrepo import TmpGitRepo, git_env

pytestmark = pytest.mark.interpreter_agnostic


@pytest.fixture
def main_branch(tmp_path, monkeypatch) -> "dict[str, str]":
    """The commits of a ``main`` whose newest landing came after one with a cancelled run."""
    repo = TmpGitRepo(tmp_path / "repo")
    for name, value in git_env(repo.root).items():
        monkeypatch.setenv(name, value)
    monkeypatch.chdir(repo.root)
    commits = {}
    for name in ("first", "green", "cancelled", "newest"):
        repo.write("a.txt", name)
        commits[name] = repo.commit(name)
    return commits


def _github(green: "str | None"):
    def api(endpoint: str, _jq: "str | None" = None, *, paginate: bool = False) -> str:
        assert not paginate
        if endpoint.endswith("/actions/runs/42"):
            return "2026-11-10T02:00:00Z\n"
        assert f"/{WORKFLOW}/runs?branch=main&status=success" in endpoint
        assert "&event=push&created=%3C2026-11-10T02:00:00Z" in endpoint
        if green is None:
            raise OSError("HTTP 502")
        return json.dumps({"head_sha": green, "html_url": "u", "created_at": "t"})

    return api


@pytest.mark.parametrize(
    ("answer", "start"),
    [("green", "green"), (None, "first"), ("f" * 40, "first")],
    ids=["the last green commit", "GitHub does not say", "a commit main does not hold"],
)
def test_changes_count_since_the_last_green_commit_or_else_since_the_first_of_all(
    main_branch, monkeypatch, capsys, answer, start
):
    monkeypatch.setattr(main_since, "gh_api", _github(main_branch.get(answer, answer)))
    assert main_since.main(["--repo", "o/r", "--run-id", "42"]) == 0
    assert capsys.readouterr().out == f"since={main_branch[start]}\n"
