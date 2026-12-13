"""The project-free workspace (#455): no root on ``OTTOPATH``, and the shim still answers.

Its entry holds otto's built-in commands and nothing a project supplies, so otto's
own source files key it (``otto.config.cache_sections.otto_source_paths``): one of
them replaced, removed or edited (an upgrade in place, an edit to a built-in command)
stales it for the shim's stat pass and the full path's digest alike, and the next
full-path TAB rewrites it. Another install keeps its own entry
(``test_install_identity.py``). Equality with
Typer over the whole tree is ``test_differential.py``'s ``free_world``.
"""

import json
import os
import subprocess
import time
from pathlib import Path

import pytest

import otto
from otto import _shim_complete as sc
from otto import bootstrap
from otto.cli.main import PENDING_SUBCMD_ARGS_KEY, app
from otto.config import cache_sections
from otto.config import completion_cache as cc
from otto.config.completion_tree import build_shim_payload
from tests._fixtures.entry_runner import bash_tab


def test_otto_source_paths_are_every_module_file_of_the_package():
    from importlib.machinery import all_suffixes

    package = Path(otto.__file__).resolve().parent
    expected = sorted(
        p
        for p in package.rglob("*")
        if p.is_file() and p.name.endswith(tuple(all_suffixes())) and "__pycache__" not in p.parts
    )
    found = cache_sections.otto_source_paths()
    assert found == expected
    # The modules that build the tree the entry holds, and the shim that reads it.
    assert package / "cli" / "main.py" in found
    assert package / "_shim_complete.py" in found


@pytest.fixture
def free_cache(tmp_path, monkeypatch):
    """The project-free entry written over two stand-in otto source files; yields them."""
    sources = []
    then = time.time_ns() - 2_000_000_000  # an edit below must visibly move the mtime
    for name in ("cli_main.py", "models.py"):
        path = tmp_path / "otto-src" / name
        path.parent.mkdir(exist_ok=True)
        path.write_text("# a built-in command\n")
        os.utime(path, ns=(then, then))
        sources.append(path)
    monkeypatch.setattr(cache_sections, "otto_source_paths", lambda: list(sources))
    monkeypatch.delenv("OTTOPATH", raising=False)
    monkeypatch.setenv("OTTO_HOME", str(tmp_path / "home"))
    bootstrap.invalidate()
    cc.write_cache(
        [], [], ["local"], shim=build_shim_payload([], app=app, pending_key=PENDING_SUBCMD_ARGS_KEY)
    )
    yield sources
    bootstrap.invalidate()


def _tab(words: str) -> "sc.Outcome":
    """The shim's outcome for *words*, its marker window lapsed so the key set is stat'ed."""
    environ = {**os.environ, **bash_tab(words)}
    marker = Path(sc.marker_path(str(Path(sc.locate_cache(environ)).parent), "names"))
    if marker.exists():
        old = time.time() - 10 * sc.WINDOW_SECONDS
        os.utime(marker, (old, old))
    return sc.answer_or_reason(environ)


def test_the_entry_is_keyed_on_otto_source_files_and_served(free_cache):
    data = json.loads(cc._cache_path().read_text())
    keys = {path for path, _mtime, _size in data["sections"]["shim"]["payload"]["keys"]}
    assert {str(path) for path in free_cache} <= keys
    assert cc.read_cache([]) is not None
    assert _tab("otto ru").items == ["run"]


@pytest.mark.parametrize("change", ["edit", "replace", "remove"])
def test_a_change_to_otto_stales_the_entry_for_the_shim_and_the_full_path(free_cache, change):
    """An edit to a built-in command, an upgrade that replaces the file, or one that
    removes it: the shim hands over as stale, so the full path rewrites the entry, and
    the full path's digest agrees that it must."""
    assert _tab("otto ru").items == ["run"], "positive control"
    assert not cc.cache_is_stale([])
    target = free_cache[0]
    if change == "edit":
        target.write_text("# a built-in command, changed\n")
    elif change == "replace":
        target.unlink()
        target.write_text("# a built-in command\n")
    else:
        target.unlink()
    out = _tab("otto ru")
    assert out.items is None
    assert out.stale, out.reason
    assert cc.cache_is_stale([])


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


def test_a_bytecode_only_install_is_keyed_on_its_module_files(tmp_path):
    """Sources stripped (``compileall -b``): the .pyc files beside the package's modules,
    and its extension modules, are what an upgrade replaces, so they key the entry. The
    bytecode cache under ``__pycache__`` is not: it follows the sources it was compiled
    from."""
    package = tmp_path / "otto"
    (package / "cli").mkdir(parents=True)
    (package / "__pycache__").mkdir()
    for rel in ("__init__.pyc", "cli/main.pyc", "_speedups.abi3.so", "__pycache__/x.pyc"):
        (package / rel).write_bytes(b"\0")
    (package / "py.typed").write_text("")
    assert cache_sections.module_files(package) == [
        package / "__init__.pyc",
        package / "_speedups.abi3.so",
        package / "cli" / "main.pyc",
    ]


def test_an_install_with_no_module_file_to_key_on_keeps_no_project_free_entry(
    tmp_path, monkeypatch
):
    """A zip-imported or frozen otto has no file on disk to stat: an empty key set would
    never go stale, so no entry is written and the shim, finding none, hands over."""
    monkeypatch.setattr(cache_sections, "otto_source_paths", list)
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
