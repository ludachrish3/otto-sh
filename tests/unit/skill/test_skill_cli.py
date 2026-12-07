"""``otto skill install``: the command, its shim bypass, and its registration."""

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from otto._agent_skills import SKILL_NAMES
from tests._fixtures.project_scaffold import make_project

runner = CliRunner()

HINT_PATH = ".agents/skills/<name>/SKILL.md"


def _skill_app():
    from otto.cli.skill import skill_app

    return skill_app


@pytest.fixture
def proj(tmp_path):
    path = tmp_path / "proj"
    path.mkdir()
    return path


def test_install_prints_one_line_per_skill(proj):
    result = runner.invoke(_skill_app(), ["install", "--path", str(proj)])
    assert result.exit_code == 0, result.output
    lines = result.stdout.splitlines()
    assert lines[: len(SKILL_NAMES)] == [f"installed  {name}" for name in SKILL_NAMES]
    assert HINT_PATH in result.stdout.split("\n", len(SKILL_NAMES))[-1]
    for name in SKILL_NAMES:
        assert (proj / ".agents" / "skills" / name / "SKILL.md").is_file()
    assert not (proj / ".claude").exists()


def test_install_outside_a_project_says_so_and_installs(proj):
    """A directory with no ``.otto/`` gets one note line; the install and exit code are as ever."""
    result = runner.invoke(_skill_app(), ["install", "--path", str(proj)])
    assert result.exit_code == 0, result.output
    assert result.stderr.splitlines() == [
        f"note: no otto project found in {proj} (it has no .otto/); installed the skills anyway"
    ]
    for name in SKILL_NAMES:
        assert (proj / ".agents" / "skills" / name / "SKILL.md").is_file()


def test_install_into_a_project_prints_no_note(proj):
    (proj / ".otto").mkdir()
    result = runner.invoke(_skill_app(), ["install", "--path", str(proj)])
    assert result.exit_code == 0, result.output
    assert result.stderr == ""
    check = runner.invoke(_skill_app(), ["install", "--check", "--path", str(proj)])
    assert check.exit_code == 0, check.output
    assert check.stderr == ""


def test_a_second_install_reports_unchanged(proj):
    runner.invoke(_skill_app(), ["install", "--path", str(proj)])
    result = runner.invoke(_skill_app(), ["install", "--path", str(proj)])
    assert result.exit_code == 0, result.output
    assert result.stdout.splitlines()[: len(SKILL_NAMES)] == [
        f"unchanged  {name}" for name in SKILL_NAMES
    ]


def test_claude_makes_the_links(proj):
    result = runner.invoke(_skill_app(), ["install", "--claude", "--path", str(proj)])
    assert result.exit_code == 0, result.output
    for name in SKILL_NAMES:
        link = proj / ".claude" / "skills" / name
        assert link.is_symlink()
        assert str(link.readlink()) == f"../../.agents/skills/{name}"


def test_check_exit_codes(proj):
    runner.invoke(_skill_app(), ["install", "--path", str(proj)])
    clean = runner.invoke(_skill_app(), ["install", "--check", "--path", str(proj)])
    assert clean.exit_code == 0, clean.output

    gone = proj / ".agents" / "skills" / "otto-labs"
    shutil.rmtree(gone)
    result = runner.invoke(_skill_app(), ["install", "--check", "--path", str(proj)])
    assert result.exit_code == 1
    assert f"missing  otto-labs  {gone}" in result.output
    assert not gone.exists(), "--check writes nothing"


def test_check_with_claude_names_a_missing_link(proj):
    runner.invoke(_skill_app(), ["install", "--path", str(proj)])
    result = runner.invoke(_skill_app(), ["install", "--check", "--claude", "--path", str(proj)])
    assert result.exit_code == 1
    for name in SKILL_NAMES:
        assert f"link-missing  {name}  {proj / '.claude' / 'skills' / name}" in result.output
    assert not (proj / ".claude").exists()


def test_refusal_is_one_clean_line(proj):
    foreign = proj / ".agents" / "skills" / "otto-labs"
    foreign.mkdir(parents=True)
    (foreign / "SKILL.md").write_text("---\nname: otto-labs\ndescription: mine\n---\n")
    result = runner.invoke(_skill_app(), ["install", "--path", str(proj)])
    assert result.exit_code == 1
    assert result.stderr.startswith("error: ")
    assert len(result.stderr.strip().splitlines()) == 1
    assert "otto-labs" in result.stderr
    assert "Traceback" not in result.output
    assert not (proj / ".agents" / "skills" / "otto-instructions").exists()


def test_a_missing_path_is_one_clean_line(tmp_path):
    absent = tmp_path / "absent"
    result = runner.invoke(_skill_app(), ["install", "--path", str(absent)])
    assert result.exit_code == 1
    assert result.stderr.startswith("error: ")
    assert len(result.stderr.strip().splitlines()) == 1
    assert "Traceback" not in result.output
    assert not absent.exists()


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory permissions")
def test_an_unwritable_path_is_one_clean_line(proj):
    proj.chmod(0o555)
    try:
        result = runner.invoke(_skill_app(), ["install", "--path", str(proj)])
    finally:
        proj.chmod(0o755)
    assert result.exit_code == 1
    assert result.stderr.startswith("error: ")
    assert len(result.stderr.strip().splitlines()) == 1
    assert "Traceback" not in result.output
    assert list(proj.iterdir()) == []


# ── The shim bypass: no project is loaded, no user code imported ─────────────


def _shim_env(tmp_path: Path, ottopath: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("OTTO")}
    env.pop("COLUMNS", None)
    # Typer forces a Rich terminal under any of these, and with the suite's
    # TERM=dumb Rich then renders 80 columns and ignores COLUMNS, on both entry
    # paths alike. CI sets GITHUB_ACTIONS; they are removed to model a user's
    # piped run, not the runner.
    for var in ("GITHUB_ACTIONS", "FORCE_COLOR", "PY_COLORS"):
        env.pop(var, None)
    return {
        **env,
        "OTTOPATH": ottopath,
        "OTTO_HOME": str(tmp_path / "home"),
        "OTTO_XDIR": str(tmp_path / "xdir"),
    }


def _shim(args: list[str], env: dict[str, str], *flags: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, *flags, "-m", "otto", *args],
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )


def _broken_project(tmp_path: Path) -> str:
    root = make_project(
        tmp_path / "broken",
        name="broken",
        extra='libs = ["lib"]\ninit = ["broken_init"]\n',
        files={"lib/broken_init.py": 'raise RuntimeError("boom")\n'},
    )
    return str(root)


@pytest.mark.parametrize("which", ["broken-init", "nonexistent"])
def test_shim_dispatches_without_bootstrap(tmp_path, which):
    ottopath = _broken_project(tmp_path) if which == "broken-init" else "/nonexistent"
    target = tmp_path / f"target-{which}"
    target.mkdir()
    env = _shim_env(tmp_path, ottopath)
    done = _shim(["skill", "install", "--path", str(target)], env, "-X", "importtime")
    assert done.returncode == 0, done.stderr[-2000:]
    assert "boom" not in done.stdout + done.stderr
    assert "otto.bootstrap" not in done.stderr
    assert "broken_init" not in done.stderr
    assert done.stdout.splitlines()[: len(SKILL_NAMES)] == [
        f"installed  {name}" for name in SKILL_NAMES
    ]


def test_skill_is_listed_in_root_help():
    from otto.cli.main import app

    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0, result.output
    assert re.search(r"^│ skill\s", result.output, re.MULTILINE), result.output


def _option_names(text: str) -> set[str]:
    return set(re.findall(r"(?<![\w-])--[a-z][a-z-]*", text))


def test_both_paths_agree(tmp_path):
    from otto._shim import NON_TTY_COLUMNS
    from otto.cli.main import app

    done = _shim(["skill", "install", "--help"], _shim_env(tmp_path, "/nonexistent"))
    assert done.returncode == 0, done.stderr[-2000:]
    rooted = runner.invoke(app, ["skill", "install", "--help"])
    assert rooted.exit_code == 0, rooted.output

    assert _option_names(done.stdout) == {"--claude", "--path", "--check", "--help"}
    assert _option_names(rooted.output) == _option_names(done.stdout)
    assert max(len(line) for line in done.stdout.splitlines()) == NON_TTY_COLUMNS


def test_the_group_help_agrees_too(tmp_path):
    """``otto skill --help`` offers no shell-completion installer the root path lacks."""
    from otto.cli.main import app

    done = _shim(["skill", "--help"], _shim_env(tmp_path, "/nonexistent"))
    assert done.returncode == 0, done.stderr[-2000:]
    rooted = runner.invoke(app, ["skill", "--help"])
    assert rooted.exit_code == 0, rooted.output
    assert _option_names(done.stdout) == _option_names(rooted.output) == {"--help"}
    assert "install" in done.stdout
