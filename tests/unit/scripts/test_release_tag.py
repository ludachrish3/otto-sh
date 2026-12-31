"""scripts/release_tag.py: ``make release-tag`` tags main's tip after the release pull request.

The record is judged before anything touches the remote; then main's tree and
version must be the record's. main's CI is never read (#1554): the certified
tree passed its local gate and its pull request's CI before the merge.
"""

import os
import subprocess
from pathlib import Path

import pytest

import scripts.release_record as rr
import scripts.release_tag as rt
import tests._fixtures.fake_gh as fg
from scripts import process_group as pg
from scripts.gate_stamp_common import GateError
from tests._fixtures.gitrepo import TmpGitRepo, failing_ls_tree, git_env

pytestmark = pytest.mark.interpreter_agnostic

_started = pg.process_start(os.getpid())
assert _started is not None
RUN = rr.RunIdentity(os.getpid(), _started)


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TmpGitRepo:
    """A scratch repo at 0.18.1, ``main`` pushed to a bare ``origin``.

    The script's git runs with the hermetic environment.
    """
    scratch = TmpGitRepo(tmp_path / "work")
    scratch.write(
        "pyproject.toml",
        "[tool.bumpversion]\n"
        'current_version = "0.18.1"\n'
        'tag_name = "v{new_version}"\n'
        'tag_message = "Release v{new_version}"\n'
        "[tool.pytest.ini_options]\n"
        'testpaths = ["tests"]\n',
    )
    scratch.commit("base")
    bare = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True, env=git_env(tmp_path))
    scratch.git("remote", "add", "origin", str(bare))
    scratch.git("push", "-q", "origin", "main")
    for name, value in git_env(scratch.root).items():
        monkeypatch.setenv(name, value)
    return scratch


def _certified(repo: TmpGitRepo, *, tree: "str | None" = None, version: str = "0.18.1") -> None:
    judged = repo.git("rev-parse", "HEAD").strip()
    rr.write_pending(repo.root, RUN, trusted_run="u", trusted_head=judged)
    rr.set_bed_run(repo.root, RUN, "99")
    rr.set_bed_head(repo.root, RUN, "99", judged)
    rr.certify(
        repo.root,
        RUN,
        head=repo.git("rev-parse", "HEAD").strip(),
        tree=tree or repo.git("rev-parse", "HEAD^{tree}").strip(),
        version=version,
    )


def _tag(repo: TmpGitRepo) -> int:
    return rt.release_tag(repo.root, remote="origin")


def test_no_record_and_a_pending_record_refuse(repo, capsys):
    assert _tag(repo) == 1
    assert "no release record" in capsys.readouterr().err
    rr.write_pending(repo.root, RUN, trusted_run="u", trusted_head="h")
    assert _tag(repo) == 1
    assert "the record is pending" in capsys.readouterr().err


def test_a_tree_or_version_that_is_not_the_record_s_refuses(repo, capsys):
    _certified(repo, tree="0" * 40)
    assert _tag(repo) == 1
    assert "not the certified tree" in capsys.readouterr().err
    _certified(repo, version="0.19.0")
    assert _tag(repo) == 1
    assert "0.19.0" in capsys.readouterr().err


def test_a_green_match_tags_main_s_tip_with_the_configured_name_and_pushes_it(repo):
    _certified(repo)
    sha = repo.git("rev-parse", "HEAD").strip()
    assert _tag(repo) == 0
    assert repo.git("rev-parse", "v0.18.1^{commit}").strip() == sha
    assert repo.git("tag", "-l", "-n1", "v0.18.1").split(None, 1)[1].strip() == "Release v0.18.1"
    assert repo.git("ls-remote", "--tags", "origin", "refs/tags/v0.18.1").strip() != ""


@pytest.mark.parametrize("final", ["landed", "tip-certified"])
def test_a_landed_and_a_tip_certified_record_are_accepted(repo, final):
    _certified(repo)  # writes pending then certified for RUN with HEAD's sha, tree and 0.18.1
    if final == "landed":
        rr.mark_landed(repo.root, RUN, url="https://x/pull/1")
    else:
        rr.tip_certified(
            repo.root,
            RUN,
            head=repo.git("rev-parse", "HEAD").strip(),
            tree=repo.git("rev-parse", "HEAD^{tree}").strip(),
            version="0.18.1",
        )
    assert _tag(repo) == 0


def test_a_local_tag_left_by_a_failed_push_is_reused_and_pushed(repo, capsys):
    _certified(repo)
    sha = repo.git("rev-parse", "HEAD").strip()
    repo.git("tag", "-a", "v0.18.1", "-m", "Release v0.18.1", sha)
    assert _tag(repo) == 0
    assert f"reusing the local tag v0.18.1 on {sha[:12]}" in capsys.readouterr().out
    assert repo.git("ls-remote", "--tags", "origin", "refs/tags/v0.18.1").strip() != ""


@pytest.mark.parametrize("other", ["commit", "message"])
def test_a_local_tag_that_is_not_the_release_s_refuses_and_pushes_nothing(repo, capsys, other):
    sha = repo.git("rev-parse", "HEAD").strip()
    if other == "commit":
        repo.write("y", "2")
        stray = repo.commit("elsewhere")
        repo.git("reset", "-q", "--hard", sha)
        repo.git("tag", "-a", "v0.18.1", "-m", "Release v0.18.1", stray)
        said = f"points at {stray[:12]}, not main's tip {sha[:12]}"
    else:
        repo.git("tag", "-a", "v0.18.1", "-m", "something else", sha)
        said = "Release v0.18.1"
    _certified(repo)
    assert _tag(repo) == 1
    err = capsys.readouterr().err
    assert "the local tag v0.18.1" in err
    assert said in err
    assert "git tag -d v0.18.1" in err
    assert repo.git("ls-remote", "--tags", "origin").strip() == ""


def test_the_tag_name_and_message_come_from_the_bumpversion_config():
    config = {"tag_name": "v{new_version}", "tag_message": "Release v{new_version}"}
    assert rt.tag_for(config, "1.2.3") == ["v1.2.3", "Release v1.2.3"]


def test_an_unknown_placeholder_in_the_tag_format_is_named_as_such():
    config = {"tag_name": "v{new_verison}", "tag_message": "Release v{new_version}"}
    with pytest.raises(rr.ReleaseError, match=r"unknown placeholder \{new_verison\}"):
        rt.tag_for(config, "1.2.3")


def test_the_tag_format_is_main_s_not_the_working_tree_s(repo):
    _certified(repo)
    text = (repo.root / "pyproject.toml").read_text()
    (repo.root / "pyproject.toml").write_text(text.replace('"v{new_version}"', '"x{new_version}"'))
    assert _tag(repo) == 0
    assert repo.git("tag", "--list").split() == ["v0.18.1"]


def test_a_main_without_a_bumpversion_table_refuses(repo, capsys):
    repo.write("pyproject.toml", "[tool.other]\nx = 1\n")
    repo.commit("drop the table")
    repo.git("push", "-q", "origin", "main")
    # A certificate for this very tree, written as it would stand (certify itself needs the table).
    record = rr.Record(
        "certified",
        RUN,
        repo.git("rev-parse", "HEAD").strip(),
        repo.git("rev-parse", "HEAD^{tree}").strip(),
        "0.18.1",
        None,
        "now",
    )
    rr._store(repo.root, record)
    assert _tag(repo) == 1
    assert "tool.bumpversion" in capsys.readouterr().err
    assert repo.git("tag", "--list") == ""


def test_the_tag_is_pushed_without_reading_main_s_ci(repo, tmp_path, monkeypatch):
    """#1554: a gh that answers nothing does not stop the tag; it is never called."""
    _certified(repo)
    bin_dir = fg.install_fake_gh(tmp_path / "bin", [])
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    assert rt.main(["--repo", str(repo.root)]) == 0
    assert fg.gh_calls(bin_dir) == []
    assert repo.git("ls-remote", "--tags", "origin", "refs/tags/v0.18.1").strip() != ""


def test_the_command_takes_no_ci_wait_options():
    """No flag brings the wait back: the parser refuses the old ones."""
    for flag in ("--wait-minutes", "--interval", "--required"):
        with pytest.raises(SystemExit) as exc:
            rt.main([flag, "1"])
        assert exc.value.code == 2


def test_a_main_without_a_pyproject_or_one_git_cannot_read_refuses(repo, monkeypatch):
    head = repo.git("rev-parse", "HEAD").strip()
    repo.git("rm", "-q", "pyproject.toml")
    gone = repo.commit("no pyproject")
    with pytest.raises(rr.ReleaseError, match=r"has no pyproject\.toml"):
        rt._bumpversion_at(repo.root, gone)
    failing_ls_tree(monkeypatch)
    with pytest.raises(GateError, match="simulated failure"):
        rt._bumpversion_at(repo.root, head)
