"""Remote path expansion in ``get``/``put``: ``~``, globs and backslash, as the shell reads them.

Driven through a real :class:`~otto.host.local_host.LocalHost`, whose shell
is this machine's, so every rule below is the shell's own answer rather than
a fake's. The rules are stated once in :ref:`remote-path-expansion`.
"""

import pwd
import shutil
import subprocess
from pathlib import Path

import pytest

from otto.host.local_host import LocalHost
from otto.host.remote_path import (
    expansion_command,
    literally,
    needs_expansion,
    refuse_expansion,
)
from otto.utils import Status


def _files(root: Path, *names: str) -> None:
    root.mkdir(parents=True, exist_ok=True)
    for name in names:
        (root / name).write_text(name)


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/var/log/app.log", False),
        ("relative/dir", False),
        ("a b; rm -rf x", False),
        ("$HOME/x", False),
        ("/x/~", False),
        ("~", True),
        ("~/core", True),
        ("~root/x", True),
        ("/var/log/*.log", True),
        ("a?c", True),
        ("[ab].txt", True),
        ("a\\*b", True),
    ],
)
def test_only_a_leading_tilde_a_glob_or_a_backslash_needs_expanding(path, expected):
    assert needs_expansion(path) is expected


@pytest.mark.asyncio
async def test_a_glob_fetches_each_match_keyed_by_the_match(tmp_path: Path):
    src = tmp_path / "src"
    _files(src, "a.log", "b.log", "c.txt")
    dest = tmp_path / "dest"
    dest.mkdir()

    result = await LocalHost().get([src / "*.log"], dest)

    assert result.status is Status.Success, result.msg
    assert sorted(result.value) == [src / "a.log", src / "b.log"]
    assert sorted(p.name for p in dest.iterdir()) == ["a.log", "b.log"]


@pytest.mark.asyncio
async def test_a_glob_that_matches_nothing_fails_that_source_and_the_rest_still_transfer(
    tmp_path: Path,
):
    src = tmp_path / "src"
    _files(src, "keep.txt")
    dest = tmp_path / "dest"
    dest.mkdir()
    pattern = src / "*.log"

    result = await LocalHost().get([pattern, src / "keep.txt"], dest)

    assert result.status is Status.Error
    assert not result.value[pattern].is_ok
    assert "no match" in result.value[pattern].msg
    assert result.value[src / "keep.txt"].is_ok, result.value[src / "keep.txt"].msg
    assert (dest / "keep.txt").read_text() == "keep.txt"


@pytest.mark.asyncio
async def test_nothing_but_unmatched_globs_transfers_nothing(tmp_path: Path):
    dest = tmp_path / "dest"
    dest.mkdir()
    pattern = tmp_path / "*.none"

    result = await LocalHost().get([pattern], dest)

    assert result.status is Status.Error
    assert list(result.value) == [pattern]
    assert list(dest.iterdir()) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("hostile", ["a b;touch INJECTED", "$(touch INJECTED)", "`touch INJECTED`"])
async def test_a_glob_under_a_hostile_directory_name_matches_and_runs_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hostile: str
):
    monkeypatch.chdir(tmp_path)
    src = tmp_path / hostile
    _files(src, "x.log")
    dest = tmp_path / "dest"
    dest.mkdir()

    result = await LocalHost().get([src / "*.log"], dest)

    assert result.status is Status.Success, result.msg
    assert (dest / "x.log").read_text() == "x.log"
    assert not (tmp_path / "INJECTED").exists()
    assert not (src / "INJECTED").exists()


@pytest.mark.asyncio
async def test_a_backslash_makes_a_glob_character_literal(tmp_path: Path):
    src = tmp_path / "src"
    _files(src, "a*b", "axb")
    dest = tmp_path / "dest"
    dest.mkdir()
    escaped = Path(f"{src}/a\\*b")

    result = await LocalHost().get([escaped], dest)

    assert result.status is Status.Success, result.msg
    assert list(result.value) == [escaped]
    assert [p.name for p in dest.iterdir()] == ["a*b"]


@pytest.mark.asyncio
async def test_an_escaped_glob_character_inside_a_pattern_stays_literal(tmp_path: Path):
    src = tmp_path / "src"
    _files(src, "a*1.log", "ab1.log")
    dest = tmp_path / "dest"
    dest.mkdir()

    result = await LocalHost().get([Path(f"{src}/a\\*?.log")], dest)

    assert result.status is Status.Success, result.msg
    assert [p.name for p in dest.iterdir()] == ["a*1.log"]


@pytest.mark.asyncio
async def test_expand_false_sends_a_name_holding_glob_characters_as_written(tmp_path: Path):
    src = tmp_path / "src"
    _files(src, "[1].log", "1.log")
    dest = tmp_path / "dest"
    dest.mkdir()

    result = await LocalHost().get([src / "[1].log"], dest, expand=False)

    assert result.status is Status.Success, result.msg
    assert [p.name for p in dest.iterdir()] == ["[1].log"]


@pytest.mark.asyncio
async def test_a_leading_tilde_is_the_home_and_the_key_is_the_path_as_passed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    home = tmp_path / "home"
    _files(home, "core")
    monkeypatch.setenv("HOME", str(home))
    dest = tmp_path / "dest"
    dest.mkdir()

    result = await LocalHost().get([Path("~/core")], dest)

    assert result.status is Status.Success, result.msg
    assert list(result.value) == [Path("~/core")]
    assert (dest / "core").read_text() == "core"


def test_tilde_name_is_that_users_home_and_an_unknown_name_stays_as_written():
    root_home = pwd.getpwnam("root").pw_dir
    run = subprocess.run(
        ["sh", "-c", expansion_command("~root/x")], capture_output=True, text=True, check=True
    )
    assert run.stdout == f"{root_home}\n"
    run = subprocess.run(
        ["sh", "-c", expansion_command("~no_such_user_otto/x")],
        capture_output=True,
        text=True,
        check=True,
    )
    assert run.stdout == "~no_such_user_otto\n"


@pytest.mark.parametrize("shell", ["sh", "bash", "dash", "busybox"])
def test_every_posix_shell_matches_the_escaped_pattern_alike(tmp_path: Path, shell: str):
    """The pattern rides an unquoted ``$p``; every shell otto meets must glob it the same way."""
    if shutil.which(shell) is None:
        pytest.skip(f"{shell} is not installed")
    argv = [shell, "sh", "-c"] if shell == "busybox" else [shell, "-c"]
    _files(tmp_path / "d d", "a*1.log", "ab1.log", "c.log", ".hidden.log")

    run = subprocess.run(
        [*argv, expansion_command(f"{tmp_path}/d d/a\\*?.log", base=None)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert run.stdout == f"{tmp_path}/d d/a*1.log\n"
    run = subprocess.run(
        [*argv, expansion_command(f"{tmp_path}/d d/*.log", base=None)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert run.stdout.splitlines() == [
        f"{tmp_path}/d d/a*1.log",
        f"{tmp_path}/d d/ab1.log",
        f"{tmp_path}/d d/c.log",
    ]


@pytest.mark.asyncio
async def test_a_recursive_get_keeps_tree_names_that_look_like_globs_literal(tmp_path: Path):
    """The walked names go back through ``get``; ``[1]`` there is a name, not a class."""
    tree = tmp_path / "tree"
    _files(tree, "a[1].txt", "a1.txt")
    dest = tmp_path / "dest"
    dest.mkdir()

    result = await LocalHost().get([tree], dest, recursive=True)

    assert result.status is Status.Success, result.msg
    assert (dest / "tree" / "a[1].txt").read_text() == "a[1].txt"
    assert (dest / "tree" / "a1.txt").read_text() == "a1.txt"


@pytest.mark.asyncio
async def test_a_recursive_get_of_a_glob_walks_each_matched_directory(tmp_path: Path):
    _files(tmp_path / "logs-a", "1.log")
    _files(tmp_path / "logs-b", "2.log")
    _files(tmp_path / "other", "3.log")
    dest = tmp_path / "dest"
    dest.mkdir()

    result = await LocalHost().get([tmp_path / "logs-*"], dest, recursive=True)

    assert result.status is Status.Success, result.msg
    assert sorted(result.value) == [tmp_path / "logs-a", tmp_path / "logs-b"]
    assert (dest / "logs-a" / "1.log").exists()
    assert (dest / "logs-b" / "2.log").exists()
    assert not (dest / "other").exists()


@pytest.mark.asyncio
async def test_put_expands_a_tilde_destination(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    home = tmp_path / "home"
    (home / "drop").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    src = tmp_path / "f.txt"
    src.write_text("data")

    result = await LocalHost().put([src], Path("~/drop"))

    assert result.status is Status.Success, result.msg
    assert (home / "drop" / "f.txt").read_text() == "data"


@pytest.mark.asyncio
async def test_a_put_destination_glob_must_match_exactly_one_path(tmp_path: Path):
    (tmp_path / "d1").mkdir()
    (tmp_path / "d2").mkdir()
    src = tmp_path / "f.txt"
    src.write_text("data")

    result = await LocalHost().put([src], tmp_path / "d*")

    assert result.status is Status.Error
    assert "matches 2 paths" in result.value[src].msg
    assert not (tmp_path / "d1" / "f.txt").exists()

    one = await LocalHost().put([src], tmp_path / "d1*")
    assert one.status is Status.Success, one.msg
    assert (tmp_path / "d1" / "f.txt").read_text() == "data"


def test_embedded_hosts_refuse_a_path_that_needs_a_shell():
    with pytest.raises(NotImplementedError, match=r"zephyr1: get path '\*\.log' needs a shell"):
        refuse_expansion("zephyr1", "get", [Path("/RAM:/a"), Path("*.log")])
    refuse_expansion("zephyr1", "get", [Path("/RAM:/a b")])


def test_literally_passes_expand_false_only_to_a_get_that_declares_it():
    """A custom family without the keyword never expands, so it is called as before."""

    class Declares:
        async def get(self, src_files, dest_dir, *, expand=True): ...

    class Older:
        async def get(self, src_files, dest_dir, *, concurrent=True): ...

    class Swallows:
        async def get(self, src_files, dest_dir, **kwargs): ...

    assert literally(Declares().get) == {"expand": False}
    assert literally(Older().get) == {}
    assert literally(Swallows().get) == {}
    assert literally(LocalHost().get) == {"expand": False}
