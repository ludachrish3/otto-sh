"""``scripts/release_preflight.py``: what ``make release`` refuses and clears before it builds.

Every test builds the hostile state itself in a throwaway repo. The dev VM
happening to carry a stale directory is not evidence of anything.
"""

import subprocess
from pathlib import Path

import pytest

from scripts import release_preflight as rp
from tests._fixtures.gitrepo import git_env

pytestmark = pytest.mark.interpreter_agnostic


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, env=git_env(repo))


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A committed checkout with one real package and the release's ignore lines."""
    root = tmp_path / "repo"
    (root / "src" / "otto" / "real").mkdir(parents=True)
    (root / "src" / "otto" / "real" / "__init__.py").write_text("")
    (root / "pyproject.toml").write_text('[tool.pytest.ini_options]\ntestpaths = ["tests"]\n')
    (root / "docs").mkdir()
    (root / "docs" / "index.md").write_text("# otto\n")
    (root / ".gitignore").write_text(
        "__pycache__/\nreports/\ntests/project5/build/\ntests/project_ctr/build/\ndocs/generated.md\n"
        "tests/ignored_*.py\nweb/node_modules/\n"
    )
    _git(root, "init", "-q", "-b", "main")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "base")
    remote = tmp_path / "remote.git"
    _git(tmp_path, "init", "-q", "--bare", str(remote))
    _git(root, "remote", "add", "origin", str(remote))
    _git(root, "push", "-q", "-u", "origin", "main")
    # A release runs on a pushed branch at main's tip: the state the preflight admits.
    _git(root, "checkout", "-q", "-b", "release/next")
    _git(root, "push", "-q", "-u", "origin", "release/next")
    # The script spawns git with the inherited environment, as `make release` does.
    for name, value in git_env(root).items():
        monkeypatch.setenv(name, value)
    return root


def _write(path: Path, text: str = "x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


@pytest.mark.parametrize(
    "stray",
    [
        "docs/cli/cov/instrumenting/renamed-matrix.md",
        "src/otto/new_module.py",
        "tests/unit/test_new.py",
        "schemas/new.schema.json",
        "web/src/new.test.ts",
    ],
)
def test_an_untracked_file_under_a_read_root_is_refused_and_named(repo, capsys, stray):
    _write(repo / stray)

    assert rp.preflight(repo) == 1

    err = capsys.readouterr().err
    assert f"  {stray}\n" in err
    assert "refusing to release" in err


def test_a_refusal_removes_nothing(repo):
    _write(repo / "docs" / "stray.md")
    observations = _write(repo / "reports" / "conformance-observations" / "a.json")

    assert rp.preflight(repo) == 1

    assert observations.exists(), "a refused release still cleared run output"


def test_untracked_files_outside_the_read_roots_are_allowed(repo):
    _write(repo / "todo" / "notes.md")
    _write(repo / "scratch.txt")

    assert rp.preflight(repo) == 0


def test_a_built_library_left_in_a_regenerated_build_directory_does_not_refuse(repo):
    """The release's own tests build it (and the preflight clears it): it is no source of ours."""
    built = _write(repo / "tests" / "project5" / "build" / "lib" / "plt32_to_pc32.py")

    assert rp.preflight(repo) == 0
    assert not built.exists()


def test_the_web_dependencies_are_ignored_and_not_listed(repo):
    _write(repo / "web" / "node_modules" / "pkg" / "index.js")

    assert rp.preflight(repo) == 0


def test_an_ignored_file_under_a_read_root_is_not_refused(repo):
    _write(repo / "docs" / "generated.md")

    assert rp.preflight(repo) == 0


def _states(repo: Path) -> "dict[str, Path]":
    """The files the refusals below are about, so a refusal is checked to remove nothing."""
    return {"observations": _write(repo / "reports" / "conformance-observations" / "a.json")}


def test_a_modified_tracked_file_is_refused_and_named_before_anything_is_cleared(repo, capsys):
    """What the coverage stamp used to refuse: the run must be of the committed tree."""
    observations = _states(repo)["observations"]
    (repo / "docs" / "index.md").write_text("# changed\n")

    assert rp.preflight(repo) == 1

    err = capsys.readouterr().err
    assert "docs/index.md" in err
    assert "modified or staged" in err
    assert observations.exists()


def test_a_staged_change_is_refused_and_named(repo, capsys):
    (repo / "docs" / "index.md").write_text("# staged\n")
    _git(repo, "add", "docs/index.md")

    assert rp.preflight(repo) == 1

    assert "docs/index.md" in capsys.readouterr().err


def test_an_ignored_python_source_under_a_test_root_is_refused_and_named(repo, capsys):
    """git status never lists it, yet the suite would import it."""
    _write(repo / "tests" / "ignored_x.py")

    assert rp.preflight(repo) == 1

    assert "tests/ignored_x.py" in capsys.readouterr().err


def test_another_interpreter_than_the_primary_is_refused(repo, capsys):
    assert rp.preflight(repo, primary="3.10", python="3.12.4") == 1

    err = capsys.readouterr().err
    assert "3.12.4" in err
    assert "3.10" in err


def test_the_primary_interpreter_is_accepted_whatever_its_patch_level(repo):
    assert rp.preflight(repo, primary="3.10", python="3.10.22") == 0


def test_a_command_line_variable_is_refused_and_named(repo, capsys):
    observations = _states(repo)["observations"]

    assert rp.preflight(repo, overridden=["COVERAGE_THRESHOLD", "MAKE"]) == 1

    err = capsys.readouterr().err
    assert "COVERAGE_THRESHOLD, MAKE" in err
    assert "command line" in err
    assert observations.exists()


def test_no_override_and_the_primary_interpreter_pass(repo):
    assert rp.preflight(repo, primary="3.10", python="3.10.4", overridden=[]) == 0


def test_the_command_line_names_primary_and_every_override(repo, capsys):
    argv = ["--repo", str(repo), "--primary", "3.99", "--overridden", "A", "--overridden", "B"]

    assert rp.main(argv) == 1

    err = capsys.readouterr().err
    assert "A, B" in err
    assert "3.99" in err


def test_stale_observations_and_the_bed_builds_are_cleared_and_reported(repo, capsys):
    stale = [
        _write(repo / "reports" / "conformance-observations" / "bed-1.json"),
        _write(repo / "reports" / "kmodcov-observations" / "obs.json"),
        _write(repo / "tests" / "project5" / "build" / "lib" / "old_name.c"),
        _write(repo / "tests" / "project_ctr" / "build" / "otto-cov-ctr-runtime.tar"),
    ]
    kept = _write(repo / "reports" / "coverage" / "index.html")

    assert rp.preflight(repo) == 0

    out = capsys.readouterr().out
    for path in stale:
        assert not path.exists(), f"{path} survived the preflight"
    assert "removed reports/conformance-observations" in out
    assert "removed reports/kmodcov-observations" in out
    assert "removed tests/project5/build" in out
    assert "removed tests/project_ctr/build" in out
    assert kept.exists(), "the preflight removed run output it does not own"


def test_a_package_left_holding_only_bytecode_is_removed(repo, capsys):
    orphan = repo / "src" / "otto" / "retired"
    _write(orphan / "__pycache__" / "__init__.cpython-310.pyc")
    nested = repo / "src" / "otto" / "real" / "gone"
    _write(nested / "sub" / "__pycache__" / "m.cpython-310.pyc")

    assert rp.preflight(repo) == 0

    assert not orphan.exists()
    assert not nested.exists()
    assert (repo / "src" / "otto" / "real" / "__init__.py").exists()
    out = capsys.readouterr().out
    assert "removed src/otto/retired" in out
    assert "removed src/otto/real/gone" in out


def test_a_package_with_a_source_file_is_kept_with_its_bytecode(repo):
    _write(repo / "src" / "otto" / "real" / "__pycache__" / "__init__.cpython-310.pyc")

    assert rp.preflight(repo) == 0

    assert (repo / "src" / "otto" / "real" / "__pycache__").exists()


def test_an_empty_directory_under_the_package_root_is_removed(repo):
    """An empty directory imports as a namespace package too; removing it is harmless."""
    (repo / "src" / "otto" / "empty").mkdir()

    assert rp.preflight(repo) == 0

    assert not (repo / "src" / "otto" / "empty").exists()


def test_an_unpushed_commit_is_refused_and_named_before_anything_is_cleared(repo, capsys):
    _write(repo / "docs" / "new.md")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "feat: not pushed yet")
    stale = _write(repo / "reports" / "conformance-observations" / "cell.json")

    assert rp.preflight(repo) == 1

    err = capsys.readouterr().err
    assert "feat: not pushed yet" in err
    assert "git push" in err
    assert stale.exists(), "a refusal clears nothing"


def test_a_release_from_main_is_refused(repo, capsys):
    _git(repo, "checkout", "-q", "main")

    assert rp.preflight(repo) == 1

    assert "refusing to release from main" in capsys.readouterr().err


def test_a_detached_head_is_refused(repo, capsys):
    _git(repo, "checkout", "-q", "--detach")

    assert rp.preflight(repo) == 1

    assert "detached HEAD" in capsys.readouterr().err


def test_a_release_branch_at_main_s_tip_passes(repo):
    assert rp.preflight(repo) == 0  # the fixture's state


def _commit_pushed(repo: Path, name: str) -> None:
    _write(repo / name)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", f"feat: {name}")
    _git(repo, "push", "-q")


@pytest.mark.parametrize("where", ["ahead", "behind"])
def test_a_branch_that_is_not_main_s_tip_is_refused(repo, capsys, where):
    if where == "ahead":
        _commit_pushed(repo, "f")  # release/next is one commit past main
    else:
        _git(repo, "checkout", "-q", "main")
        _commit_pushed(repo, "g")  # main moved on
        _git(repo, "checkout", "-q", "release/next")

    assert rp.preflight(repo) == 1

    assert "is not origin/main's tip" in capsys.readouterr().err


def test_a_git_failure_is_a_refusal_not_a_traceback(repo, capsys, monkeypatch):
    def broken(*args, **kwargs):
        raise rp.GateError("git broke")

    monkeypatch.setattr(rp, "_git", broken)

    assert rp.preflight(repo) == 1

    assert "release-preflight: refusing to release: git broke" in capsys.readouterr().err


def test_a_branch_with_no_upstream_is_refused(repo, capsys):
    _git(repo, "branch", "--unset-upstream")

    assert rp.preflight(repo) == 1

    assert "no upstream" in capsys.readouterr().err


def test_a_clean_checkout_passes_and_changes_nothing(repo, capsys):
    before = sorted(p.relative_to(repo) for p in repo.rglob("*") if ".git" not in p.parts)

    assert rp.preflight(repo) == 0

    after = sorted(p.relative_to(repo) for p in repo.rglob("*") if ".git" not in p.parts)
    assert after == before
    assert "removed" not in capsys.readouterr().out


def test_a_symlinked_observations_dir_is_unlinked_and_its_target_is_kept(repo, tmp_path):
    outside = _write(tmp_path / "elsewhere" / "keep.json")
    (repo / "reports").mkdir()
    (repo / "reports" / "x-observations").symlink_to(outside.parent, target_is_directory=True)

    assert rp.preflight(repo) == 0

    assert not (repo / "reports" / "x-observations").exists()
    assert outside.exists(), "the preflight followed a symlink out of the checkout"
