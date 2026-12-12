"""The root lab flags are gone, not aliased: ``otto lab list`` / ``otto lab show`` replace them.

The CLI golden records commands, not flags, so ``check-breaking`` cannot name a
removed flag: these tests do. Each removed spelling is an unknown option (exit
2), completion offers none of them, the ``lab show`` positional completes a
composite the same from a warm cache and a cold load, and a cache written
before ``lab show`` existed is rebuilt rather than served.
"""

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from otto.cli.main import app

REMOVED_ROOT_FLAGS = ["--list-labs", "--show-lab", "--lab-depth", "--list-hosts"]
"""The four root flags ``otto lab list`` and ``otto lab show`` replace."""

REPLACEMENTS = {
    "--list-labs": "otto lab list",
    "--show-lab": "otto lab show",
    "--lab-depth": "otto lab show --depth N",
    "--list-hosts": "otto lab show --depth 1",
}
"""What each removed flag's error points to, written out here rather than read from the table."""

PRE_CHANGE_SCHEMA = 37
"""The completion cache schema written while the removed flags still existed."""


@pytest.mark.parametrize("flag", REMOVED_ROOT_FLAGS)
def test_removed_root_flag_is_unknown_option(flag):
    argv = [flag, "1"] if flag == "--lab-depth" else [flag]
    result = CliRunner().invoke(app, argv, env={"OTTO_LAB": ""})
    assert result.exit_code == 2, result.output
    assert "No such option" in result.output
    _assert_points_to(result.output, flag)


@pytest.mark.parametrize("argv", [["--lab-depth=2"], ["--lab-depth", "2", "run"]])
def test_removed_flag_spellings_point_alike(argv):
    """``--flag=value`` and a flag before a command point to the same replacement."""
    result = CliRunner().invoke(app, argv, env={"OTTO_LAB": ""})
    assert result.exit_code == 2, result.output
    _assert_points_to(result.output, "--lab-depth")


def test_host_list_hosts_is_unknown_option():
    result = CliRunner().invoke(app, ["host", "--list-hosts"], env={"OTTO_LAB": ""})
    assert result.exit_code == 2, result.output
    assert "No such option" in result.output
    _assert_points_to(result.output, "--list-hosts")


def test_an_unknown_flag_that_never_existed_keeps_clicks_guess():
    result = CliRunner().invoke(app, ["--show-tim"], env={"OTTO_LAB": ""})
    assert result.exit_code == 2, result.output
    assert "was removed" not in result.output
    assert "--show-time" in result.output


def _assert_points_to(output: str, flag: str) -> None:
    """The error names *flag* as removed and its replacement, and offers no guess."""
    flat = " ".join(output.replace("│", " ").split())
    assert f"{flag} was removed; use {REPLACEMENTS[flag]}" in flat, output
    assert "Possible options" not in flat, output


@pytest.fixture(scope="module")
def written(tmp_path_factory) -> "tuple[dict[str, str], Path]":
    """The shim project's environment, its cache written by a real ``otto --help``."""
    from tests._fixtures.shim_project import make_shim_project
    from tests._fixtures.warm_tab import cli_env, run_otto

    root = tmp_path_factory.mktemp("removed-flags")
    env = cli_env(make_shim_project(root), root / "home")
    result = run_otto(env, "--help")
    assert result.returncode == 0, result.stdout + result.stderr
    (path,) = (root / "home").rglob("completion_cache.json")
    return env, path


@pytest.mark.parametrize("line", ["otto --", "otto host --"], ids=["root", "host"])
def test_completion_offers_no_removed_flag(written, line):
    from tests._fixtures.warm_tab import shim_answer, typer_tab

    env, _path = written
    removed = {*REMOVED_ROOT_FLAGS}
    typer_words = typer_tab(env, line)
    assert typer_words, "the TAB offered no flag at all"
    assert not removed & set(typer_words)
    shim_words = shim_answer(env, line).items
    assert shim_words is not None
    assert not removed & set(shim_words)


@pytest.mark.parametrize(
    "line", ["otto lab show east+", "otto -I shimsut lab show east+"], ids=["plain", "-I"]
)
def test_lab_show_positional_completes_lab_names_warm_and_cold(written, tmp_path, line):
    """``a+<TAB>`` completes the in-progress segment alike from the cache and a cold load."""
    from tests._fixtures.warm_tab import cold_tab, shim_tab, typer_tab

    env, _path = written
    warm = shim_tab(env, line)
    assert warm == ["east+west"]
    assert typer_tab(env, line) == warm
    assert cold_tab(env, tmp_path / "cold-home", line) == warm


def test_pre_change_completion_cache_refreshes(written):
    """A cache in the schema written before ``lab show`` existed is a miss, then rebuilt.

    Schema 37 is the last one whose writers knew the removed flags and no
    ``lab show``; the cache keys on the projects' files, not otto's code, so only
    the schema bump stops a surviving 37 entry from offering the old tree.
    """
    from otto.config import completion_cache as cc
    from tests._fixtures.warm_tab import run_otto, shim_answer

    env, path = written
    data = json.loads(path.read_text())
    tree = data["sections"]["shim"]["payload"]["tree"]
    lab = tree["commands"]["lab"]
    lab["commands"] = {k: v for k, v in lab["commands"].items() if k != "show"}
    data["schema"] = PRE_CHANGE_SCHEMA
    path.write_text(json.dumps(data))
    assert shim_answer(env, "otto lab s").items is None  # a miss, not the old tree
    rebuilt = run_otto(env, "--help")
    assert rebuilt.returncode == 0, rebuilt.stdout + rebuilt.stderr
    assert json.loads(path.read_text())["schema"] == cc.SCHEMA_VERSION > PRE_CHANGE_SCHEMA
    assert "show" in (shim_answer(env, "otto lab s").items or [])
