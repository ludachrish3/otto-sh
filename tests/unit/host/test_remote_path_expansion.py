"""Remote path expansion in ``get``/``put``: ``~``, globs and backslash, as the shell reads them.

Driven through a real :class:`~otto.host.local_host.LocalHost`, whose shell
is this machine's, so every rule below is the shell's own answer rather than
a fake's. The rules are stated once in :ref:`remote-path-expansion`.
"""

import asyncio
import pwd
import shutil
import subprocess
from pathlib import Path

import pytest

from otto.host.local_host import LocalHost
from otto.host.remote_path import (
    escape,
    expansion_command,
    literally,
    needs_expansion,
    refuse_expansion,
)
from otto.result import Result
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
    """``~name`` is that user's home; an all-digit name is not one (bash's ``~0`` is its stack)."""
    assert not needs_expansion("~0/x")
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


def _run_matching_with(shell: str, command: str) -> "subprocess.CompletedProcess[str]":
    """Run *command* with *shell* as the ``sh`` that does the matching."""
    assert command.startswith("sh -c ")
    inner = "busybox sh" if shell == "busybox" else shell
    return subprocess.run(
        ["sh", "-c", f"{inner} -c {command[len('sh -c ') :]}"],
        capture_output=True,
        text=True,
        check=True,
    )


@pytest.mark.parametrize("shell", ["sh", "bash", "dash", "busybox"])
def test_every_shell_that_can_be_sh_matches_the_escaped_pattern_alike(tmp_path: Path, shell: str):
    """Whatever ``sh`` is on the host (dash, bash, BusyBox ash), the match is the same."""
    if shutil.which(shell) is None:
        pytest.skip(f"{shell} is not installed")
    _files(tmp_path / "d d", "a*1.log", "ab1.log", "c.log", ".hidden.log")

    run = _run_matching_with(shell, expansion_command(f"{tmp_path}/d d/a\\*?.log"))
    assert run.stdout == f"{tmp_path}/d d/a*1.log\n"
    run = _run_matching_with(shell, expansion_command(f"{tmp_path}/d d/*.log"))
    assert run.stdout.splitlines() == [
        f"{tmp_path}/d d/a*1.log",
        f"{tmp_path}/d d/ab1.log",
        f"{tmp_path}/d d/c.log",
    ]


@pytest.mark.parametrize("login_shell", ["bash", "zsh", "dash"])
def test_the_login_shell_only_starts_the_match(tmp_path: Path, login_shell: str):
    """zsh does not glob an unquoted parameter, and a session may have run ``set -f``."""
    if shutil.which(login_shell) is None:
        pytest.skip(f"{login_shell} is not installed")
    _files(tmp_path, "a.log", "b.log")

    run = subprocess.run(
        [login_shell, "-c", f"set -f; {expansion_command(f'{tmp_path}/*.log')}"],
        capture_output=True,
        text=True,
        check=True,
    )

    assert run.stdout.splitlines() == [f"{tmp_path}/a.log", f"{tmp_path}/b.log"]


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
        refuse_expansion("zephyr1", "get", [Path("/RAM:/a"), Path("*.log")], why="none")
    refuse_expansion("zephyr1", "get", [Path("/RAM:/a b")], why="none")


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


@pytest.mark.asyncio
async def test_a_match_whose_name_holds_a_newline_refuses_its_source(tmp_path: Path):
    """Printed one per line, ``x\\nb.log`` would read as ``x`` and ``b.log``, two other files."""
    _files(tmp_path, "x\nb.log", "x", "b.log")
    dest = tmp_path / "dest"
    dest.mkdir()

    result = await LocalHost().get([tmp_path / "*.log"], dest)

    assert result.status is Status.Error
    assert "newline" in result.value[tmp_path / "*.log"].msg
    assert list(dest.iterdir()) == []


@pytest.mark.asyncio
async def test_two_sources_reporting_under_one_key_is_an_error_in_either_order(tmp_path: Path):
    r"""The glob ``a*`` matches the file ``a\*``; the escaped ``a\*`` names a missing ``a*``."""
    _files(tmp_path, "a\\*")
    glob, escaped = Path(f"{tmp_path}/a*"), Path(f"{tmp_path}/a\\*")
    for order in ([glob, escaped], [escaped, glob]):
        dest = tmp_path / f"dest{len(list(tmp_path.iterdir()))}"
        dest.mkdir()

        result = await LocalHost().get(order, dest)

        assert result.status is Status.Error
        assert "names both" in result.value[escaped].msg


def test_a_base_that_cannot_be_entered_matches_nothing_there(tmp_path: Path):
    """A failed ``cd`` must not leave the pattern to match wherever the shell happened to be."""
    run = subprocess.run(
        ["sh", "-c", expansion_command("*", base=str(tmp_path / "gone"))],
        check=False,
        capture_output=True,
        text=True,
    )
    assert run.returncode == 3
    assert run.stdout == ""


@pytest.mark.asyncio
async def test_a_relative_glob_reports_absolute_matches_from_the_process_cwd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """The local copy reads a relative path from otto's cwd, not the session's moved one."""
    _files(tmp_path / "work", "a.log")
    monkeypatch.chdir(tmp_path / "work")
    host = LocalHost()
    dest = tmp_path / "dest"
    dest.mkdir()
    try:
        await host.run("cd /")
        result = await host.get([Path("*.log")], dest)
    finally:
        await host.close()

    assert result.status is Status.Success, result.msg
    assert list(result.value) == [tmp_path / "work" / "a.log"]
    assert (dest / "a.log").read_text() == "a.log"


@pytest.mark.asyncio
async def test_a_dry_run_expands_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from otto.host import remote_path
    from tests.conftest import active_context

    async def no_command(*a, **k):  # pragma: no cover — failing is the point
        raise AssertionError("a dry run sent an expansion command")

    monkeypatch.setattr(remote_path, "exec_own", no_command)
    with active_context(dry_run=True):
        expansion = await remote_path.expand_sources(
            LocalHost(), [Path("~/x"), tmp_path / "*.log"], expand=True
        )
        dest = await remote_path.expand_dest(LocalHost(), Path("~/d*"), expand=True)

    assert expansion.sources == [Path("~/x"), tmp_path / "*.log"]
    assert dest == Path("~/d*")


def test_escape_reads_back_as_exactly_itself():
    for text in ("/srv/drop[1]", "/a*b/c?d", "~x/y", "/back\\slash"):
        assert escape(text) != text
        assert remote_path_unescape(escape(text)) == text
    assert escape("/plain/dir") == "/plain/dir"


def remote_path_unescape(text: str) -> str:
    from otto.host.remote_path import _unescape

    return _unescape(text)


class _Recorder:
    """A unix host's shell and transfer, recorded: the shell is this machine's ``sh``."""

    def __init__(self) -> None:
        self.commands: list[tuple[str, "str | None"]] = []
        self.dests: list[Path] = []
        self.sources: list[list[Path]] = []

    async def exec_own(self, host, command, **kw):
        from otto.result import CommandResult

        self.commands.append((command, kw.get("user")))
        proc = await asyncio.create_subprocess_exec(
            "sh", "-c", command, stdout=asyncio.subprocess.PIPE
        )
        out, _ = await proc.communicate()
        status = Status.Success if proc.returncode == 0 else Status.Failed
        return CommandResult(
            status=status, output=out.decode(), command=command, retcode=proc.returncode or 0
        )

    def transfer(self, user):
        recorder = self

        class _Transfer:
            async def put_files(self, *, src_files, dest_dir, **_):
                from otto.host.transfer.base import aggregate_transfer

                recorder.dests.append(dest_dir)
                return aggregate_transfer(
                    per_file={f: Result(status=Status.Success, value=dest_dir) for f in src_files}
                )

            async def get_files(self, *, src_files, dest_dir, **_):
                from otto.host.transfer.base import aggregate_transfer

                recorder.sources.append(list(src_files))
                return aggregate_transfer(
                    per_file={f: Result(status=Status.Success, value=dest_dir) for f in src_files}
                )

        return _Transfer()


@pytest.fixture
def unix(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    from otto.host import remote_path
    from otto.host.unix_host import UnixHost
    from otto.logger.mode import LogMode
    from otto.host.element import Element
    from otto.host.login_proxy import Cred

    def make(**fields):
        host = UnixHost(
            ip="10.0.0.1",
            element=Element(name="box"),
            creds=[Cred(login="user", password="pass")],
            log=LogMode.QUIET,
            **fields,
        )
        recorder = _Recorder()
        monkeypatch.setattr(remote_path, "exec_own", recorder.exec_own)
        monkeypatch.setattr(host, "_transfer_for", recorder.transfer)
        monkeypatch.setattr(host, "_refuse_establishing", lambda verb: None)
        return host, recorder

    return make


@pytest.mark.asyncio
async def test_unix_put_keeps_a_default_dest_dir_literal(unix, tmp_path: Path):
    """``default_dest_dir`` is config: its ``[1]`` is a name, never a character class."""
    drop = tmp_path / "drop[1]"
    (drop / "sub1").mkdir(parents=True)
    (tmp_path / "drop1").mkdir()
    host, recorder = unix(default_dest_dir=drop)
    src = tmp_path / "f.txt"
    src.write_text("x")

    plain = await host.put([src], Path("."))
    globbed = await host.put([src], Path("sub*"))

    assert plain.is_ok, plain.msg
    assert globbed.is_ok, globbed.msg
    assert recorder.dests == [drop, drop / "sub1"]
    assert len(recorder.commands) == 1, "a literal destination costs no command"


@pytest.mark.asyncio
async def test_unix_put_expands_a_tilde_before_default_dest_dir(
    unix, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    host, recorder = unix(default_dest_dir=Path("/opt"))
    src = tmp_path / "f.txt"
    src.write_text("x")

    result = await host.put([src], Path("~/drop"))

    assert result.is_ok, result.msg
    assert recorder.dests == [tmp_path / "home" / "drop"]


@pytest.mark.asyncio
async def test_unix_get_expands_as_the_transfer_user(unix, tmp_path: Path):
    _files(tmp_path, "a.log")
    host, recorder = unix()

    result = await host.get([tmp_path / "*.log"], tmp_path / "dest", user="deploy")

    assert result.is_ok, result.msg
    assert [user for _, user in recorder.commands] == ["deploy"]
    assert recorder.sources == [[tmp_path / "a.log"]]


@pytest.mark.asyncio
async def test_unix_ftp_refuses_a_path_its_own_login_may_not_see(unix, tmp_path: Path):
    host, _ = unix(transfer="ftp")

    with pytest.raises(NotImplementedError, match="ftp transfer logs in with its own"):
        await host.get([Path("~/core")], tmp_path)
    with pytest.raises(NotImplementedError, match="ftp transfer logs in with its own"):
        await host.put([tmp_path / "f"], Path("/srv/*"))


@pytest.mark.asyncio
async def test_a_container_expands_as_the_user_its_files_are_chowned_to(
    monkeypatch: pytest.MonkeyPatch,
):
    from otto.host import docker_host
    from otto.host.docker_host import DockerContainerHost

    seen: list = []

    async def refusing(host, dest, **kw):
        seen.append((dest, kw.get("user"), kw.get("base")))
        return Result(status=Status.Error, msg="stop here")

    monkeypatch.setattr(docker_host, "expand_dest", refusing)
    host = DockerContainerHost.__new__(DockerContainerHost)
    object.__setattr__(host, "user", "svc")

    await DockerContainerHost.put(host, [Path("f")], Path("~/cfg"))
    await DockerContainerHost.put(host, [Path("f")], Path("~/cfg"), user="app")

    assert seen == [(Path("~/cfg"), "svc", "/"), (Path("~/cfg"), "app", "/")]
