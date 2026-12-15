"""The project-free workspace (#455): no root on ``OTTOPATH``, and the shim still answers.

Its entry holds otto's built-in commands and nothing a project supplies, so its key
set is empty: what stales it is the code it was built from, which the file records by
content for every entry alike (``otto.home_root.code_to_store``;
``test_code_identity.py`` changes it). Another install keeps its own entry
(``test_install_identity.py``). Equality with Typer over the whole tree is
``test_differential.py``'s ``free_world``.
"""

import os
import subprocess

import pytest

from otto import _shim_complete as sc
from otto import bootstrap, home_root
from otto.cli.main import PENDING_SUBCMD_ARGS_KEY, app
from otto.config import cache_sections
from otto.config import completion_cache as cc
from otto.config.completion_tree import build_shim_payload
from tests._fixtures.entry_runner import bash_tab


def test_the_project_free_entry_has_no_key_path_and_is_served(tmp_path, monkeypatch):
    monkeypatch.delenv("OTTOPATH", raising=False)
    monkeypatch.setenv("OTTO_HOME", str(tmp_path / "home"))
    bootstrap.invalidate()
    try:
        assert cache_sections.section_by_name("names").key_paths([]) == []
        cc.write_cache(
            [],
            [],
            ["local"],
            shim=build_shim_payload([], app=app, pending_key=PENDING_SUBCMD_ARGS_KEY),
        )
        assert cc.read_cache([]) is not None
        assert sc.answer_or_reason({**os.environ, **bash_tab("otto ru")}).items == ["run"]
    finally:
        bootstrap.invalidate()


@pytest.mark.parametrize("ottopath", ["missing", " "], ids=["absent root", "blank root"])
def test_a_malformed_ottopath_keeps_its_diagnostic_beside_a_warm_project_free_entry(
    tmp_path, ottopath
):
    """A root that does not exist is not the project-free workspace: with that entry warm,
    the TAB still hands over and the full path prints the same one-line error it does
    with no cache at all."""
    from otto.config.env import is_otto_env_var
    from tests._fixtures.paths import OTTO_BIN

    env = {k: v for k, v in os.environ.items() if not is_otto_env_var(k) and k != "OTTOPATH"}
    env.update(OTTO_HOME=str(tmp_path / "home"), PYTHONDONTWRITEBYTECODE="1", **bash_tab("otto ru"))

    def tab(**extra: str) -> "subprocess.CompletedProcess[str]":
        return subprocess.run(
            [str(OTTO_BIN)],  # the console script: the full path reads a TAB by its name
            env={**env, **extra},
            cwd=tmp_path,
            capture_output=True,
            text=True,
            check=False,
        )

    for _ in range(2):  # the full path writes the entry, then the shim answers from it
        done = tab()
        assert (done.returncode, done.stdout) == (0, "run\n"), done.stderr
    assert sc.answer_or_reason(env).items == ["run"]
    bad = tab(OTTOPATH=ottopath)
    assert bad.returncode == 1
    assert bad.stdout == ""
    assert bad.stderr == f"error: Path {tmp_path / ottopath} does not exist\n"
    assert sc.answer_or_reason({**env, "OTTOPATH": ottopath}).reason == "no cache file"


def test_an_install_with_no_module_file_on_disk_keeps_no_project_free_entry(tmp_path, monkeypatch):
    """A zip-imported or frozen otto has no file on disk to digest: its entry would
    never go stale, so none is written and the shim, finding none, hands over."""
    monkeypatch.setattr(home_root, "code_on_disk", lambda: False)
    monkeypatch.delenv("OTTOPATH", raising=False)
    monkeypatch.setenv("OTTO_HOME", str(tmp_path / "home"))
    bootstrap.invalidate()
    try:
        assert not cc.keeps_entries([])
        cc.write_cache(
            [],
            [],
            ["local"],
            shim=build_shim_payload([], app=app, pending_key=PENDING_SUBCMD_ARGS_KEY),
        )
        path = cc._cache_path()
        assert path is not None
        assert not path.exists()
        out = sc.answer_or_reason({**os.environ, **bash_tab("otto ru")})
        assert (out.items, out.reason) == (None, "no cache file")
    finally:
        bootstrap.invalidate()


def test_otto_runs_from_module_files_on_disk():
    assert home_root.code_on_disk()
