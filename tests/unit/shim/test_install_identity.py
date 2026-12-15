"""Two installs of otto sharing one ``OTTO_HOME`` keep separate completion entries (#455).

Every worktree venv, a pipx copy and another otto version all read and write the same
home. Each install's entry lives under its own directory of the workspace home
(``otto.home_root.install_dirname``), and the identity it was written by
is stored in it and compared before anything in it is served, by the shim and the
full path alike: an entry another install wrote is never answered from.

The second install is a copy of the otto package with one command only it has,
imported ahead of the venv's own; each install runs in its own process, as a console
script would.
"""

import json
import os
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

import otto
from otto import _shim_complete as sc
from otto import home_root
from otto.config import completion_cache as cc
from tests._fixtures.entry_runner import bash_tab

_DRIVER = textwrap.dedent(
    """
    import json, os, sys
    package_parent, mode = sys.argv[1], sys.argv[2]
    if package_parent:
        sys.path.insert(0, package_parent)
    sys.argv = ["otto"]
    if mode == "tab":
        from otto._shim import main
        main()
    elif mode == "shim":
        from otto import _shim_complete as sc
        out = sc.answer_or_reason(dict(os.environ))
        print(json.dumps({"items": out.items, "reason": out.reason, "stale": out.stale,
                          "path": sc.locate_cache(dict(os.environ)), "file": sc.__file__}))
    """
)

_ONLY_IN_B = textwrap.dedent(
    '''

    @app.command("rumble")
    def _rumble() -> None:
        """A command only the second install has."""
    '''
)


@pytest.fixture
def two_installs(tmp_path):
    """The venv's install (A, ``""``) and a copy with one more command (B), one shared home."""
    package = Path(otto.__file__).parent
    b_parent = tmp_path / "install-b"
    shutil.copytree(package, b_parent / "otto", ignore=shutil.ignore_patterns("__pycache__"))
    with (b_parent / "otto" / "cli" / "main.py").open("a") as fh:
        fh.write(_ONLY_IN_B)
    driver = tmp_path / "driver.py"
    driver.write_text(_DRIVER)
    env = {k: v for k, v in os.environ.items() if not k.startswith("OTTO") and k != "OTTOPATH"}
    env.update(OTTO_HOME=str(tmp_path / "home"), PYTHONDONTWRITEBYTECODE="1", **bash_tab("otto ru"))

    def run(install: str, mode: str) -> str:
        done = subprocess.run(
            [sys.executable, str(driver), install, mode],
            env=env,
            cwd=tmp_path,
            capture_output=True,
            text=True,
            check=False,
        )
        assert done.returncode == 0, done.stderr
        return done.stdout

    def tab(install: str) -> list[str]:
        """The full path's answer, which (re)writes this install's entry."""
        return run(install, "tab").split()

    def shim(install: str) -> dict:
        return json.loads(run(install, "shim"))

    return str(b_parent), tab, shim


def test_two_installs_sharing_a_home_each_keep_and_serve_their_own_tree(two_installs):
    b, tab, shim = two_installs
    a = ""
    assert shim(b)["file"].startswith(b), "positive control: B imports its own copy"
    assert tab(a) == ["run"]
    assert tab(b) == ["rumble", "run"]
    # Both entries written: each shim answers its own install's tree...
    assert shim(a)["items"] == ["run"]
    assert shim(b)["items"] == ["rumble", "run"]
    # ...from its own file, so neither write invalidated the other's entry.
    assert shim(a)["path"] != shim(b)["path"]
    assert tab(a) == ["run"]
    assert shim(b)["items"] == ["rumble", "run"]


def test_the_install_identity_is_one_function_the_shim_and_the_writers_share():
    """The shim and the cache's writers call the same ``otto.home_root`` functions.

    One implementation, not a mirror kept equal by a parity check: each name is
    the leaf's own function object, so the shim cannot look in another
    ``install-<hash8>`` directory than the one the writer used.
    """
    assert sc.install_identity is home_root.install_identity
    assert sc.install_dirname is home_root.install_dirname
    # The cache's writers import the leaf where they read or write a file; a
    # module-level copy of either name would be a second definition to drift.
    assert not hasattr(cc, "install_identity")
    assert not hasattr(cc, "install_dirname")
    identity = home_root.install_identity()
    assert identity["package"] == str(Path(otto.__file__).parent)
    assert identity["prefix"] == sys.prefix
    assert home_root.install_dirname() == home_root.install_dirname(identity)


@pytest.fixture
def free_entry(tmp_path, monkeypatch):
    """This install's project-free entry, written by the full path; yields its path."""
    from otto import bootstrap
    from otto.cli.main import PENDING_SUBCMD_ARGS_KEY, app
    from otto.config.completion_tree import build_shim_payload

    monkeypatch.delenv("OTTOPATH", raising=False)
    monkeypatch.setenv("OTTO_HOME", str(tmp_path / "home"))
    bootstrap.invalidate()
    cc.write_cache(
        [], [], ["local"], shim=build_shim_payload([], app=app, pending_key=PENDING_SUBCMD_ARGS_KEY)
    )
    path = cc._cache_path()
    assert path is not None
    assert path.parent.name == home_root.install_dirname()
    yield path
    bootstrap.invalidate()


def test_an_entry_another_install_wrote_is_handed_over_by_the_shim_and_missed_by_the_full_path(
    free_entry, monkeypatch
):
    """A file that reached this install's directory from another (copied, or a digest
    collision) names that install's identity: neither reader answers from it."""
    environ = {**os.environ, **bash_tab("otto ru")}
    assert sc.answer_or_reason(environ).items == ["run"], "positive control"
    assert cc.read_cache([]) is not None, "positive control"
    data = json.loads(free_entry.read_text())
    data["install"] = {**data["install"], "package": "/elsewhere/site-packages/otto"}
    free_entry.write_text(json.dumps(data))
    out = sc.answer_or_reason(environ)
    assert out.items is None
    assert out.stale
    assert out.reason == "another install's cache"
    assert cc.read_cache([]) is None


def test_importing_the_completion_cache_does_not_load_the_install_identity():
    """Every tracked command imports ``completion_cache``; only one that reads or
    writes a cache file needs the identity. Loading ``otto.home_root`` at import
    added a module to every tracked surface (CI's ``import-budget-delta``).
    """
    code = "import sys, otto.config.completion_cache; print('otto.home_root' in sys.modules)"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "False"
