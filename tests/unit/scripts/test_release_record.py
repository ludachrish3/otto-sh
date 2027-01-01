"""scripts/release_record.py: the release record's lifecycle, mode decision and CLI."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from packaging.version import Version

import scripts.local_gate_status as lgs
import tests._fixtures.fake_gh as fg
from scripts import gate_stamp_common
from scripts import process_group as pg
from scripts import release_record as rr
from scripts.tested_tree import NotTestedError
from tests._fixtures.gitrepo import TmpGitRepo, git_env
from tests._fixtures.paths import CHECKOUT_ROOT
from tests.unit.scripts.test_local_gate_status import _jobs, _runs

# It runs this project's own scripts, which run on one Python only.
pytestmark = pytest.mark.interpreter_agnostic

_started = pg.process_start(os.getpid())
assert _started is not None
RUN = rr.RunIdentity(os.getpid(), _started)


_PYPROJECT = (
    '[tool.bumpversion]\ncurrent_version = "0.18.1"\n'
    '[[tool.bumpversion.files]]\nfilename = "pyproject.toml"\n'
    '[[tool.bumpversion.files]]\nfilename = "uv.lock"\n'
    '[tool.pytest.ini_options]\ntestpaths = ["tests"]\n'
)


def _judged(repo: TmpGitRepo, *, bed_run: "str | None" = "99") -> str:
    """Start RUN's record on the real HEAD and record that GitHub's lanes were judged on it."""
    head = repo.git("rev-parse", "HEAD").strip()
    rr.write_pending(repo.root, RUN, trusted_run="u", trusted_head=head)
    if bed_run:
        rr.set_bed_run(repo.root, RUN, bed_run)
        rr.set_bed_head(repo.root, RUN, bed_run, head, "7")
    return head


@pytest.fixture
def repo(tmp_path: Path) -> TmpGitRepo:
    """A scratch repo at version 0.18.1 with a bare ``origin``."""
    scratch = TmpGitRepo(tmp_path / "work")
    scratch.write("pyproject.toml", _PYPROJECT)
    scratch.write("uv.lock", "otto-sh 0.18.1\n")
    scratch.write("CHANGELOG.md", "# changes\n")
    scratch.write("src/m.py", "x = 1\n")
    scratch.write("tests/test_a.py", "")
    scratch.write(".gitignore", "reports/\ntests/ignored_*.py\n")
    scratch.commit("base")
    bare = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True, env=git_env(tmp_path))
    scratch.git("remote", "add", "origin", str(bare))
    scratch.git("push", "-q", "origin", "main")
    return scratch


def test_a_run_starts_pending_and_a_second_run_overwrites_a_certificate(repo: TmpGitRepo) -> None:
    head = _judged(repo)
    rr.certify(repo.root, RUN, head=head, tree="t", version="0.18.1")
    record = rr.read(repo.root)
    assert record is not None
    assert record.state == "certified"
    rr.write_pending(
        repo.root, rr.RunIdentity(RUN.pid, RUN.pid_started + 1), trusted_run="u", trusted_head="h"
    )
    record = rr.read(repo.root)
    assert record is not None
    assert record.state == "pending"
    assert record.tree is None


def test_certify_landed_and_tip_certified_follow_the_lifecycle_of_one_run(repo: TmpGitRepo) -> None:
    other = rr.RunIdentity(RUN.pid, RUN.pid_started + 1)
    with pytest.raises(rr.ReleaseError):
        rr.certify(repo.root, RUN, head="h", tree="t", version="v")  # no pending yet
    head = _judged(repo)
    with pytest.raises(rr.ReleaseError):
        rr.certify(repo.root, other, head="h", tree="t", version="v")  # another run
    rr.certify(repo.root, RUN, head=head, tree="t", version="0.18.1")
    rr.mark_landed(repo.root, RUN, url="https://x/pull/1")
    record = rr.read(repo.root)
    assert record is not None
    assert (record.state, record.url, record.head, record.tree, record.version) == (
        "landed",
        "https://x/pull/1",
        head,
        "t",
        "0.18.1",
    )
    head = _judged(repo)
    rr.certify(repo.root, RUN, head=head, tree="t2", version="0.18.1")
    rr.tip_certified(repo.root, RUN, head=head, tree="t2", version="0.18.1")
    record = rr.read(repo.root)
    assert record is not None
    assert record.state == "tip-certified"


def test_landing_needs_a_certificate_by_the_same_run(repo: TmpGitRepo) -> None:
    rr.write_pending(repo.root, RUN, trusted_run="u", trusted_head="h")
    with pytest.raises(rr.ReleaseError):
        rr.mark_landed(repo.root, RUN, url="u")  # still pending
    with pytest.raises(rr.ReleaseError):
        rr.tip_certified(repo.root, RUN, head="h", tree="t", version="v")


def test_read_is_none_without_a_record(repo: TmpGitRepo) -> None:
    assert rr.read(repo.root) is None


def test_identity_refuses_an_unreadable_start(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rr.process_group, "process_start", lambda pid: None)
    with pytest.raises(rr.ReleaseError, match="readable identity"):
        rr.identity(1)


def test_mode_is_release_when_the_current_version_is_tagged_on_the_remote(
    repo: TmpGitRepo,
) -> None:
    repo.git("tag", "v0.18.1")
    repo.git("push", "-q", "origin", "v0.18.1")
    assert rr.mode(repo.root, "origin", "0.18.2") == "release"


def test_mode_is_recertify_when_the_bump_is_untagged_and_the_census_equals_it(
    repo: TmpGitRepo,
) -> None:
    assert rr.mode(repo.root, "origin", "0.18.1") == "recertify"
    assert rr.mode(repo.root, "origin", "0.19.0") == "release"
    with pytest.raises(rr.ReleaseError, match="already carries the untagged bump"):
        rr.mode(repo.root, "origin", "0.18.0")
    with pytest.raises(rr.ReleaseError):
        rr.mode(repo.root, "origin", "")


def test_the_landing_is_decided_by_the_shared_main_tip_predicate() -> None:
    assert rr.at_main_tip is gate_stamp_common.at_main_tip
    assert not hasattr(rr, "nothing_to_merge")


def test_the_cli_writes_the_states_with_make_s_pid(repo: TmpGitRepo) -> None:
    pid = str(os.getpid())
    _github_origin(repo)
    _copy_required(repo)
    assert _pending(repo, _gh(_all_success())) == 0
    rr.set_bed_run(repo.root, RUN, "99")
    rr.set_bed_head(repo.root, RUN, "99", repo.git("rev-parse", "HEAD").strip(), "7")
    assert rr.main(["--repo", str(repo.root), "certify", "--pid", pid, "--version", "0.18.1"]) == 0
    record = rr.read(repo.root)
    assert record is not None
    assert record.head == repo.git("rev-parse", "HEAD").strip()
    assert record.tree == repo.git("rev-parse", "HEAD^{tree}").strip()
    assert rr.main(["--repo", str(repo.root), "landed", "--pid", pid, "--url", "u"]) == 0
    record = rr.read(repo.root)
    assert record is not None
    assert record.state == "landed"


def test_the_cli_reports_a_refusal_on_stderr(
    repo: TmpGitRepo, capsys: pytest.CaptureFixture[str]
) -> None:
    pid = str(os.getpid())
    assert rr.main(["--repo", str(repo.root), "landed", "--pid", pid, "--url", "u"]) == 1
    assert "release-record:" in capsys.readouterr().err


def test_the_cli_mode_and_landing(repo: TmpGitRepo, capsys: pytest.CaptureFixture[str]) -> None:
    argv = ["--repo", str(repo.root), "mode", "--remote", "origin", "--census", "0.18.1"]
    assert rr.main(argv) == 0
    assert capsys.readouterr().out.strip() == "recertify"
    landing = ["--repo", str(repo.root), "landing", "--remote", "origin"]
    assert rr.main(landing) == 0
    assert capsys.readouterr().out.strip() == "tip-certified"
    repo.write("x", "1")
    repo.commit("more")
    assert rr.main(landing) == 0
    assert capsys.readouterr().out.strip() == "pull-request"


def test_a_landing_that_cannot_fetch_main_is_a_refusal_not_a_pull_request(
    repo: TmpGitRepo, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo.git("remote", "set-url", "origin", str(tmp_path / "gone.git"))
    assert rr.main(["--repo", str(repo.root), "landing", "--remote", "origin"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("release-record: origin has no main")


def test_read_fields_prints_one_value_per_line_and_empty_for_none(
    repo: TmpGitRepo, capsys: pytest.CaptureFixture[str]
) -> None:
    fields = ["--repo", str(repo.root), "read", "--fields", "state,run.pid,run.pid_started,url"]
    assert rr.main(fields) == 0
    assert capsys.readouterr().out == "\n\n\n\n", "no record: every field empty"
    head = _judged(repo)
    rr.certify(repo.root, RUN, head=head, tree="t", version="0.18.1")
    rr.mark_landed(repo.root, RUN, url="https://x/pull/1")
    assert rr.main(fields) == 0
    out = capsys.readouterr().out
    assert out.splitlines() == ["landed", str(RUN.pid), str(RUN.pid_started), "https://x/pull/1"]
    rr.write_pending(repo.root, RUN, trusted_run="u", trusted_head="h")
    assert rr.main(fields) == 0
    assert capsys.readouterr().out.splitlines() == [
        "pending",
        str(RUN.pid),
        str(RUN.pid_started),
        "",
    ]


def test_read_fields_refuses_a_field_the_record_does_not_have(
    repo: TmpGitRepo, capsys: pytest.CaptureFixture[str]
) -> None:
    rr.write_pending(repo.root, RUN, trusted_run="u", trusted_head="h")
    assert rr.main(["--repo", str(repo.root), "read", "--fields", "state,run.colour"]) == 1
    assert "release-record: the record has no field run.colour" in capsys.readouterr().err


def test_importing_the_module_does_not_load_packaging() -> None:
    """The module imports with the stdlib and tomli alone; only ``mode`` needs packaging."""
    code = (
        "import sys; "
        f"sys.path.insert(0, {str(CHECKOUT_ROOT)!r}); "
        "import scripts.release_record; "
        "sys.exit(1 if 'packaging' in sys.modules else 0)"
    )
    assert subprocess.run([sys.executable, "-I", "-c", code], check=False).returncode == 0


def test_a_corrupt_record_is_refused_not_a_traceback(
    repo: TmpGitRepo, capsys: pytest.CaptureFixture[str]
) -> None:
    repo.write(str(rr.RECORD), "{garbage")
    with pytest.raises(rr.ReleaseError, match="not a release record"):
        rr.read(repo.root)
    assert rr.main(["--repo", str(repo.root), "read"]) == 1
    assert "release-record:" in capsys.readouterr().err


def _gh(jobs: "dict[str, str] | None", status: str = "completed") -> lgs.GhRunner:
    """A gh listing one push run, viewed with *jobs* (name -> conclusion); None lists none."""
    if jobs is None:
        return fg.scripted_gh([fg.GhReply(["run", "list"], stdout=_runs())])
    return fg.scripted_gh(
        [
            fg.GhReply(["run", "list"], stdout=_runs((1, status, None))),
            fg.GhReply(["run", "view"], stdout=_jobs(status, **jobs)),
        ]
    )


def _github_origin(repo: TmpGitRepo) -> None:
    repo.git("remote", "set-url", "origin", "https://github.com/o/r.git")


def _required() -> "list[str]":
    return json.loads((CHECKOUT_ROOT / ".github/required_contexts.json").read_text())


def _all_success() -> "dict[str, str]":
    return {n: "success" for n in _required() if n not in lgs.EXCLUDED_FROM_VERDICT}


def _pending(repo: TmpGitRepo, gh: lgs.GhRunner) -> int:
    argv = ["--repo", str(repo.root), "pending", "--pid", str(os.getpid()), "--remote", "origin"]
    return rr.main(argv, gh=gh)


def _copy_required(repo: TmpGitRepo) -> None:
    repo.write(lgs.REQUIRED_CONTEXTS_FILE, json.dumps(_required()))


def test_pending_reads_main_s_verdict_once_and_records_the_trusted_run(repo: TmpGitRepo) -> None:
    _github_origin(repo)
    _copy_required(repo)
    assert _pending(repo, _gh(_all_success())) == 0
    record = rr.read(repo.root)
    assert record is not None
    assert record.state == rr.PENDING
    assert record.trusted_head == repo.git("rev-parse", "HEAD").strip()
    assert record.trusted_run == "run-url"


PULL_REQUEST_RUN = {"id": 77, "html_url": "https://example.invalid/runs/77"}


@pytest.mark.parametrize(
    ("answer", "jobs", "said"),
    [
        (PULL_REQUEST_RUN, _all_success(), ""),
        (PULL_REQUEST_RUN, {**_all_success(), "docs": "skipped"}, "docs: skipped"),
        (NotTestedError("the newest run is red"), {}, "it skipped its jobs, and the newest run is"),
        (OSError("HTTP 502"), {}, "cannot be read: HTTP 502"),
    ],
)
def test_pending_judges_a_run_that_skipped_its_jobs_by_the_pull_request_s_run(
    repo: TmpGitRepo,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    answer: "dict | Exception",
    jobs: "dict[str, str]",
    said: str,
) -> None:
    """main skipped what the pull request tested (``scripts/tested_tree.py``)."""
    _github_origin(repo)
    _copy_required(repo)
    skipped = json.loads(_jobs(**dict.fromkeys(_all_success(), "skipped")))
    gh = fg.scripted_gh(
        [
            fg.GhReply(["run", "list"], stdout=_runs((1, "completed", "success"))),
            fg.GhReply(["run", "view", "--repo", "o/r", "77"], stdout=_jobs(**jobs)),
            fg.GhReply(["run", "view"], stdout=json.dumps({**skipped, "conclusion": "success"})),
        ]
    )

    def tested_by(_api: object, slug: str, root: Path, sha: str) -> "tuple[dict, str]":
        assert (slug, root) == ("o/r", repo.root)
        assert sha == repo.git("rev-parse", "HEAD").strip()
        if isinstance(answer, Exception):
            raise answer
        return answer, "base"

    monkeypatch.setattr(rr, "tested_by", tested_by)
    assert _pending(repo, gh) == (1 if said else 0)
    assert said in capsys.readouterr().err
    assert (rr.read(repo.root) is None) == bool(said)


@pytest.mark.parametrize(
    ("jobs", "status", "said"),
    [
        ({**_all_success(), "docs": "failure"}, "completed", "is not green: docs: failure"),
        ({}, "in_progress", "is still running; wait for"),
        (None, "completed", "cannot be read"),
    ],
)
def test_pending_refuses_without_writing_when_the_run_is_red_pending_or_absent(
    repo: TmpGitRepo,
    capsys: pytest.CaptureFixture[str],
    jobs: "dict[str, str] | None",
    status: str,
    said: str,
) -> None:
    _github_origin(repo)
    _copy_required(repo)
    assert _pending(repo, _gh(jobs, status)) == 1
    assert said in capsys.readouterr().err
    assert rr.read(repo.root) is None


def test_pending_refuses_a_missing_required_job_by_name(
    repo: TmpGitRepo, capsys: pytest.CaptureFixture[str]
) -> None:
    _github_origin(repo)
    _copy_required(repo)
    jobs = _all_success()
    del jobs["import-budget"]
    assert _pending(repo, _gh(jobs)) == 1
    assert "import-budget: no job" in capsys.readouterr().err


def test_certify_landed_and_tip_certified_carry_the_trusted_run(repo: TmpGitRepo) -> None:
    def trusted() -> "tuple[str | None, str | None]":
        record = rr.read(repo.root)
        assert record is not None
        return record.trusted_run, record.trusted_head

    head = _judged(repo)
    rr.certify(repo.root, RUN, head=head, tree="t", version="0.18.1")
    assert trusted() == ("u", head)
    rr.mark_landed(repo.root, RUN, url="https://x/pull/1")
    assert trusted() == ("u", head)
    _judged(repo)
    rr.certify(repo.root, RUN, head=head, tree="t", version="0.18.1")
    rr.tip_certified(repo.root, RUN, head=head, tree="t", version="0.18.1")
    assert trusted() == ("u", head)


def test_an_old_record_without_trusted_fields_still_reads(repo: TmpGitRepo) -> None:
    old = {
        "state": "certified",
        "run": {"pid": RUN.pid, "pid_started": RUN.pid_started},
        "head": "h",
        "tree": "t",
        "version": "0.18.1",
        "url": None,
        "written_at": "2026-11-11T00:00:00Z",
    }
    repo.write(str(rr.RECORD), json.dumps(old))
    record = rr.read(repo.root)
    assert record is not None
    assert (record.trusted_run, record.trusted_head) == (None, None)


def _record_pending(repo: TmpGitRepo, required: str) -> int:
    pid = str(os.getpid())
    argv = ["--repo", str(repo.root), "pending", "--pid", pid, "--remote", "origin"]
    return rr.main([*argv, "--required", required], gh=_gh(None))


def test_a_relative_required_path_resolves_under_the_repo_with_one_refusal(
    repo: TmpGitRepo, capsys: pytest.CaptureFixture[str]
) -> None:
    # release-tag reads no required contexts since #1554; pending is the one reader
    assert _record_pending(repo, "missing/contexts.json") == 1
    err = capsys.readouterr().err.strip()
    _, said = err.split(": ", 1)
    want = f"cannot read the required contexts {repo.root / 'missing/contexts.json'}: "
    assert said.startswith(want), err
    assert "No such file or directory" in said


def test_pending_prints_one_skip_line_per_evidence_entry(
    repo: TmpGitRepo, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts import release_stages

    _github_origin(repo)
    _copy_required(repo)
    assert _pending(repo, _gh(_all_success())) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == len(release_stages.EVIDENCE)
    assert all(line.startswith("skipped ") for line in lines)


def test_the_bed_run_rides_every_later_state_and_a_new_pending_drops_it(repo: TmpGitRepo) -> None:
    other = rr.RunIdentity(RUN.pid, RUN.pid_started + 1)
    with pytest.raises(rr.ReleaseError):
        rr.set_bed_run(repo.root, RUN, "11")  # no pending yet
    head = repo.git("rev-parse", "HEAD").strip()
    rr.write_pending(repo.root, RUN, trusted_run="u", trusted_head=head)
    with pytest.raises(rr.ReleaseError):
        rr.set_bed_run(repo.root, other, "11")  # pending by another run
    rr.set_bed_run(repo.root, RUN, "11")
    rr.set_bed_head(repo.root, RUN, "11", head, "7")
    record = rr.read(repo.root)
    assert record is not None
    assert (record.state, record.bed_run, record.bed_head, record.bed_results) == (
        "pending",
        "11",
        head,
        "7",
    )
    rr.certify(repo.root, RUN, head=head, tree="t", version="0.18.1")
    record = rr.read(repo.root)
    assert record is not None
    assert (record.bed_run, record.bed_head, record.bed_results) == ("11", head, "7")
    rr.mark_landed(repo.root, RUN, url="u")
    record = rr.read(repo.root)
    assert record is not None
    assert (record.bed_run, record.bed_head, record.bed_results) == ("11", head, "7")
    _judged(repo, bed_run="12")
    rr.certify(repo.root, RUN, head=head, tree="t", version="0.18.1")
    rr.tip_certified(repo.root, RUN, head=head, tree="t", version="0.18.1")
    record = rr.read(repo.root)
    assert record is not None
    assert (record.bed_run, record.bed_head) == ("12", head)  # kept, with an id
    rr.write_pending(repo.root, RUN, trusted_run="u", trusted_head=head)
    record = rr.read(repo.root)
    assert record is not None
    assert (record.bed_run, record.bed_head, record.bed_results) == (None,) * 3  # the new run only


def test_a_record_written_before_the_bed_run_existed_reads_with_none(repo: TmpGitRepo) -> None:
    rr.write_pending(repo.root, RUN, trusted_run="u", trusted_head="h")
    path = repo.root / rr.RECORD
    data = json.loads(path.read_text())
    del data["bed_run"]
    path.write_text(json.dumps(data))
    record = rr.read(repo.root)
    assert record is not None
    assert record.bed_run is None
    assert rr.read_fields(record, ["bed_run"]) == [""]


# --- certification needs the judgement of GitHub's lanes, and holds the code to it ---


def _certify(repo: TmpGitRepo, head: "str | None" = None) -> None:
    head = head or repo.git("rev-parse", "HEAD").strip()
    rr.certify(repo.root, RUN, head=head, tree="t", version="0.18.2")


def test_certify_refuses_a_record_that_holds_no_bed_run(repo: TmpGitRepo) -> None:
    _judged(repo, bed_run=None)
    with pytest.raises(rr.ReleaseError, match="no run of the bed lanes"):
        _certify(repo)


def test_certify_refuses_a_record_whose_run_was_never_judged(repo: TmpGitRepo) -> None:
    head = repo.git("rev-parse", "HEAD").strip()
    rr.write_pending(repo.root, RUN, trusted_run="u", trusted_head=head)
    rr.set_bed_run(repo.root, RUN, "99")  # started, but `wait` never judged it
    with pytest.raises(rr.ReleaseError, match="never judged"):
        _certify(repo)


def test_certify_refuses_a_record_that_names_no_measured_results(repo: TmpGitRepo) -> None:
    _judged(repo)
    path = repo.root / rr.RECORD
    path.write_text(json.dumps(json.loads(path.read_text()) | {"bed_results": None}))
    with pytest.raises(rr.ReleaseError, match="no measured results"):
        _certify(repo)


def test_set_bed_head_needs_a_pending_record_and_is_dropped_by_a_restart(repo: TmpGitRepo) -> None:
    with pytest.raises(rr.ReleaseError):
        rr.set_bed_head(repo.root, RUN, "99", "h", "7")
    head = _judged(repo)
    rr.write_pending(repo.root, RUN, trusted_run="u", trusted_head=head)
    record = rr.read(repo.root)
    assert record is not None
    assert record.bed_head is None


def test_what_the_release_writes_after_the_judgement_may_differ_from_the_judged_head(
    repo: TmpGitRepo,
) -> None:
    """The changelog, the version files bump-my-version names and pyproject itself."""
    _judged(repo)
    repo.write("CHANGELOG.md", "# changes\n\n## 0.18.2\n")
    repo.write("uv.lock", "otto-sh 0.18.2\n")
    repo.write("pyproject.toml", _PYPROJECT.replace("0.18.1", "0.18.2"))
    repo.commit("bump")
    _certify(repo)
    record = rr.read(repo.root)
    assert record is not None
    assert record.state == "certified"


def test_a_recertification_that_commits_only_the_changelog_certifies(repo: TmpGitRepo) -> None:
    _judged(repo)
    repo.write("CHANGELOG.md", "# changes\n\n## 0.18.1 regenerated\n")
    repo.commit("docs(changelog): regenerate")
    _certify(repo)
    _judged(repo)  # and one that commits nothing
    _certify(repo)


def test_a_source_commit_made_after_the_judgement_is_refused(repo: TmpGitRepo) -> None:
    _judged(repo)
    repo.write("src/m.py", "x = 2\n")
    repo.write("CHANGELOG.md", "# changes\n\nmore\n")
    repo.commit("fix: while docs ran")
    with pytest.raises(rr.ReleaseError, match=r"src/m\.py"):
        _certify(repo)
    record = rr.read(repo.root)
    assert record is not None
    assert record.state == "pending"


def test_a_head_that_does_not_descend_from_the_judged_one_is_refused(repo: TmpGitRepo) -> None:
    _judged(repo)
    repo.git("checkout", "-q", "--orphan", "other")
    repo.write("CHANGELOG.md", "# other\n")
    repo.commit("unrelated")
    with pytest.raises(rr.ReleaseError, match="ancestor"):
        _certify(repo)


@pytest.mark.parametrize("how", ["staged", "unstaged", "ignored source"])
def test_a_dirty_checkout_is_refused_at_certification(repo: TmpGitRepo, how: str) -> None:
    _judged(repo)
    if how == "ignored source":
        repo.write("tests/ignored_x.py", "x = 1\n")
    else:
        repo.write("src/m.py", "x = 3\n")
    if how == "staged":
        repo.git("add", "src/m.py")
    with pytest.raises(rr.ReleaseError, match=r"ignored_x\.py|m\.py"):
        _certify(repo)


def test_the_files_the_bump_writes_are_read_from_the_configuration(repo: TmpGitRepo) -> None:
    assert rr.release_written_files(repo.root, "HEAD") == {
        "CHANGELOG.md",
        "pyproject.toml",
        "uv.lock",
    }


def test_a_judged_head_belongs_to_the_run_and_the_release_that_read_it(repo: TmpGitRepo) -> None:
    head = _judged(repo, bed_run=None)
    rr.set_bed_run(repo.root, RUN, "99")
    other = rr.RunIdentity(RUN.pid, RUN.pid_started + 1)
    with pytest.raises(rr.ReleaseError, match="by"):
        rr.set_bed_head(repo.root, other, "99", head, "7")  # another release
    with pytest.raises(rr.ReleaseError, match="run 99"):
        rr.set_bed_head(
            repo.root, RUN, "12", head, "7"
        )  # another run of the lanes than the judged one
    record = rr.read(repo.root)
    assert record is not None
    assert record.bed_head is None
    rr.set_bed_head(repo.root, RUN, "99", head, "7")


# --- the version files change by the version and nothing else ---


def _real_config() -> "dict[str, object]":
    import tomli

    from tests._fixtures.paths import CHECKOUT_ROOT

    return tomli.loads((CHECKOUT_ROOT / "pyproject.toml").read_text())["tool"]["bumpversion"]


def _versions() -> "tuple[str, str, str]":
    """The version the checkout's own files are at, the next patch, and one that is no next.

    The checkout may be at a pre-release (``1.2.0rc1``), so the numbers come from the parsed one.
    """
    old = str(_real_config()["current_version"])
    at = Version(old)
    return old, f"{at.major}.{at.minor}.{at.micro + 1}", f"{at.major}.{at.minor}.{at.micro + 9}"


_OLD, _NEW, _WRONG = _versions()


def _real_release_repo(repo: TmpGitRepo) -> "tuple[list[str], str]":
    """The scratch repo holds the checkout's own bump files (its pyproject, lock, version
    constant and skill pages), at the version the checkout is at; returns the files and HEAD."""
    from tests._fixtures.paths import CHECKOUT_ROOT

    files = [entry["filename"] for entry in _real_config()["files"]]  # type: ignore[union-attr]
    for name in files:
        repo.write(name, (CHECKOUT_ROOT / name).read_text())
    lock = repo.root / "uv.lock"
    # another package at the very version number the release moves from
    lock.write_text(lock.read_text() + f'\n[[package]]\nname = "other"\nversion = "{_OLD}"\n')
    repo.write("CHANGELOG.md", "# changes\n")
    repo.commit("real files")
    return files, _judged(repo)


def _bump(repo: TmpGitRepo, files: "list[str]", old: str = _OLD, new: str = _NEW) -> None:
    """What bump-my-version does: each file's `search` becomes its `replace`."""
    for entry in _real_config()["files"]:  # type: ignore[union-attr]
        path = repo.root / entry["filename"]
        search = entry["search"].format(current_version=old)
        replace = entry["replace"].format(new_version=new)
        text = path.read_text()
        assert search in text, entry["filename"]
        path.write_text(text.replace(search, replace))
    repo.write("CHANGELOG.md", "# changes\n\n## new\n")
    repo.commit("bump")


def _certify_version(repo: TmpGitRepo, version: str = _NEW) -> None:
    rr.certify(
        repo.root,
        RUN,
        head=repo.git("rev-parse", "HEAD").strip(),
        tree="t",
        version=version,
    )


def test_a_real_bump_of_every_version_file_is_certified(repo: TmpGitRepo) -> None:
    files, _ = _real_release_repo(repo)
    assert len(files) > 3
    _bump(repo, files)
    _certify_version(repo)
    record = rr.read(repo.root)
    assert record is not None
    assert record.state == "certified"


def test_a_changed_constant_beside_the_bump_is_refused(repo: TmpGitRepo) -> None:
    files, _ = _real_release_repo(repo)
    _bump(repo, files)
    path = repo.root / "src/otto/home_root.py"
    path.write_text(path.read_text() + "EVIL = 1\n")
    repo.commit("code in the version file")
    with pytest.raises(rr.ReleaseError, match=r"src/otto/home_root\.py"):
        _certify_version(repo)


def test_a_changed_dependency_line_in_pyproject_is_refused(repo: TmpGitRepo) -> None:
    files, _ = _real_release_repo(repo)
    _bump(repo, files)
    path = repo.root / "pyproject.toml"
    path.write_text(path.read_text().replace("typer", "typerx", 1))
    repo.commit("a dependency")
    with pytest.raises(rr.ReleaseError, match=r"pyproject\.toml"):
        _certify_version(repo)


def test_a_recertification_with_a_change_in_a_version_file_is_refused(repo: TmpGitRepo) -> None:
    _real_release_repo(repo)
    path = repo.root / "src/otto/home_root.py"
    path.write_text(path.read_text() + "EVIL = 1\n")
    repo.commit("code in the version file")
    with pytest.raises(rr.ReleaseError, match=r"src/otto/home_root\.py"):
        _certify_version(repo, _OLD)


def test_a_bump_to_a_version_other_than_the_certified_one_is_refused(repo: TmpGitRepo) -> None:
    files, _ = _real_release_repo(repo)
    _bump(repo, files)
    with pytest.raises(rr.ReleaseError, match=r"home_root\.py|pyproject\.toml|uv\.lock"):
        _certify_version(repo, _WRONG)


def test_the_list_of_files_is_the_one_at_the_judged_commit_not_the_checkout_s(
    repo: TmpGitRepo,
) -> None:
    """A file added to the configuration after the judgement is not on the list."""
    _judged(repo)
    repo.write("pyproject.toml", _PYPROJECT + '[[tool.bumpversion.files]]\nfilename = "src/m.py"\n')
    repo.write("src/m.py", "x = 2\n")
    repo.commit("widen the list and use it")
    with pytest.raises(rr.ReleaseError, match=r"src/m\.py"):
        _certify(repo)


def test_a_head_that_is_not_the_one_certified_is_refused(repo: TmpGitRepo) -> None:
    """The commit compared is the one named; HEAD must still be it when the check ends."""
    judged = _judged(repo)
    repo.write("CHANGELOG.md", "# changes\n\nmore\n")
    repo.commit("later")
    with pytest.raises(rr.ReleaseError, match="HEAD is"):
        rr.certify(repo.root, RUN, head=judged, tree="t", version="0.18.2")


def test_an_untracked_file_in_a_root_the_preflight_names_is_refused_at_certification(
    repo: TmpGitRepo,
) -> None:
    _judged(repo)
    repo.write("web/src/x.test.ts", "")
    with pytest.raises(rr.ReleaseError, match=r"web/src/x\.test\.ts"):
        _certify(repo)


def test_the_cli_certifies_the_tree_of_the_commit_it_named(repo: TmpGitRepo) -> None:
    head = _judged(repo)
    pid = str(os.getpid())
    assert rr.main(["--repo", str(repo.root), "certify", "--pid", pid, "--version", "0.18.1"]) == 0
    record = rr.read(repo.root)
    assert record is not None
    assert record.head == head
    assert record.tree == repo.git("rev-parse", f"{head}^{{tree}}").strip()


def _move_a_line(repo: TmpGitRepo, name: str) -> None:
    """Swap two neighbouring lines of *name*: the same lines, one of them moved."""
    path = repo.root / name
    lines = path.read_text().splitlines(keepends=True)
    at = next(i for i in range(len(lines) - 1) if lines[i] != lines[i + 1] and lines[i].strip())
    lines[at], lines[at + 1] = lines[at + 1], lines[at]
    path.write_text("".join(lines))
    repo.commit("move a line")


def test_a_line_that_only_moves_in_a_version_file_is_refused_in_a_bump(repo: TmpGitRepo) -> None:
    files, _ = _real_release_repo(repo)
    _bump(repo, files)
    _move_a_line(repo, "src/otto/home_root.py")
    with pytest.raises(rr.ReleaseError, match=r"src/otto/home_root\.py"):
        _certify_version(repo)


def test_a_line_that_only_moves_in_a_version_file_is_refused_in_a_recertification(
    repo: TmpGitRepo,
) -> None:
    _real_release_repo(repo)
    _move_a_line(repo, "src/otto/home_root.py")
    with pytest.raises(rr.ReleaseError, match=r"src/otto/home_root\.py"):
        _certify_version(repo, _OLD)


def test_a_line_removed_and_one_added_elsewhere_is_refused(repo: TmpGitRepo) -> None:
    files, _ = _real_release_repo(repo)
    _bump(repo, files)
    path = repo.root / "src/otto/home_root.py"
    lines = path.read_text().splitlines(keepends=True)
    path.write_text("".join(lines[:5] + lines[6:]) + lines[5])  # one line to the end
    repo.commit("move to the end")
    with pytest.raises(rr.ReleaseError, match=r"src/otto/home_root\.py"):
        _certify_version(repo)


# --- a certificate is not replaced by another commit ---


def test_tip_certified_changes_the_state_only(repo: TmpGitRepo) -> None:
    head = _judged(repo)
    rr.certify(repo.root, RUN, head=head, tree="t", version="0.18.1")
    repo.write("CHANGELOG.md", "# moved on\n")
    moved = repo.commit("a commit nobody tested")
    with pytest.raises(rr.ReleaseError, match="certified"):
        rr.tip_certified(repo.root, RUN, head=moved, tree="t", version="0.18.1")
    with pytest.raises(rr.ReleaseError, match="certified"):
        rr.tip_certified(repo.root, RUN, head=head, tree="other", version="0.18.1")
    record = rr.read(repo.root)
    assert record is not None
    assert (record.state, record.head) == ("certified", head)
    rr.tip_certified(repo.root, RUN, head=head, tree="t", version="0.18.1")
    record = rr.read(repo.root)
    assert record is not None
    assert (record.state, record.head, record.tree) == ("tip-certified", head, "t")


def test_the_cli_refuses_to_certify_main_s_tip_after_the_checkout_moved(
    repo: TmpGitRepo, capsys: pytest.CaptureFixture[str]
) -> None:
    head = _judged(repo)
    pid = str(os.getpid())
    assert rr.main(["--repo", str(repo.root), "certify", "--pid", pid, "--version", "0.18.1"]) == 0
    repo.write("CHANGELOG.md", "# moved on\n")
    repo.commit("a commit nobody tested")
    assert (
        rr.main(["--repo", str(repo.root), "tip-certified", "--pid", pid, "--version", "0.18.1"])
        == 1
    )
    assert "certified" in capsys.readouterr().err
    record = rr.read(repo.root)
    assert record is not None
    assert (record.state, record.head) == ("certified", head)
