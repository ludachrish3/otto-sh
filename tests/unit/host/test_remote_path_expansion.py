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
    decode_answer,
    escape,
    expansion_command,
    keep_home,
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


def _answer(command: str, *, check: bool = True) -> "list[str] | None":
    """Run *command* with this machine's ``sh`` and decode what it printed."""
    run = subprocess.run(["sh", "-c", command], capture_output=True, text=True, check=check)
    return decode_answer(run.stdout)


def test_tilde_name_is_that_users_home_and_an_unknown_name_stays_as_written():
    """``~name`` is that user's home; an all-digit name is not one (bash's ``~0`` is its stack)."""
    assert not needs_expansion("~0/x")
    root_home = pwd.getpwnam("root").pw_dir
    assert _answer(expansion_command("~root/x")) == [root_home]
    assert _answer(expansion_command("~no_such_user_otto/x")) == ["~no_such_user_otto"]


def _run_matching_with(shell: str, command: str) -> "list[str] | None":
    """Run *command* with *shell* as the ``sh`` that does the matching; its decoded answer."""
    assert command.startswith("sh -c ")
    inner = "busybox sh" if shell == "busybox" else shell
    run = subprocess.run(
        ["sh", "-c", f"{inner} -c {command[len('sh -c ') :]}"],
        capture_output=True,
        text=True,
        check=True,
    )
    return decode_answer(run.stdout)


@pytest.mark.parametrize("shell", ["sh", "bash", "dash", "busybox"])
def test_every_shell_that_can_be_sh_matches_the_escaped_pattern_alike(tmp_path: Path, shell: str):
    """Whatever ``sh`` is on the host (dash, bash, BusyBox ash), the match is the same."""
    if shutil.which(shell) is None:
        pytest.skip(f"{shell} is not installed")
    _files(tmp_path / "d d", "a*1.log", "ab1.log", "c.log", ".hidden.log")

    escaped = _run_matching_with(shell, expansion_command(f"{tmp_path}/d d/a\\*?.log"))
    assert escaped == ["", f"{tmp_path}/d d/a*1.log"]
    every = _run_matching_with(shell, expansion_command(f"{tmp_path}/d d/*.log"))
    assert every == [
        "",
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

    assert decode_answer(run.stdout) == ["", f"{tmp_path}/a.log", f"{tmp_path}/b.log"]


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


@pytest.mark.asyncio
async def test_a_put_destination_glob_that_matches_nothing_is_the_path_as_written(
    tmp_path: Path,
):
    """As the shell leaves an unmatched word: a new directory may hold ``*``, ``?`` or ``[``."""
    src = tmp_path / "f.txt"
    src.write_text("data")
    new = tmp_path / "new[1]*?"

    result = await LocalHost().put([src], new, recursive=False)

    assert result.status is Status.Success, result.msg
    assert (new / "f.txt").read_text() == "data"


def test_embedded_hosts_refuse_a_path_that_needs_a_shell():
    with pytest.raises(NotImplementedError, match=r"zephyr1: get path '\*\.log' needs a shell"):
        refuse_expansion("zephyr1", "get", [Path("/RAM:/a"), Path("*.log")], why="none")
    refuse_expansion("zephyr1", "get", [Path("/RAM:/a b")], why="none")


class _Forwarding(LocalHost):
    """A custom family written before ``expand``: it adds a step and forwards to ``super()``."""

    forwarded: "list[list[Path]]"

    async def get(
        self, src_files, dest_dir, user=None, show_progress=True, recursive=False, concurrent=True
    ):
        type(self).forwarded.append(list(src_files) if isinstance(src_files, list) else [src_files])
        return await super().get(
            src_files,
            dest_dir,
            user=user,
            show_progress=show_progress,
            recursive=recursive,
            concurrent=concurrent,
        )


@pytest.mark.asyncio
async def test_a_forwarding_override_still_gets_otto_own_names_literally(tmp_path: Path):
    """The walk's ``a[1].txt`` reaches the inherited ``get`` as a name, through any override."""
    _Forwarding.forwarded = []
    tree = tmp_path / "tree"
    _files(tree, "a[1].txt", "a1.txt")
    dest = tmp_path / "dest"
    dest.mkdir()

    result = await _Forwarding().get([tree], dest, recursive=True)

    assert result.status is Status.Success, result.msg
    assert (dest / "tree" / "a[1].txt").read_text() == "a[1].txt"
    assert (dest / "tree" / "a1.txt").read_text() == "a1.txt"
    assert any(tree / "a[1].txt" in call for call in _Forwarding.forwarded)


@pytest.mark.asyncio
async def test_otto_own_paths_keep_their_home_and_nothing_else(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """A ``debug_log_globs`` entry ``~/app[1].log`` is the home's ``app[1].log``, not ``app1``."""
    home = tmp_path / "home"
    _files(home, "app[1].log", "app1.log")
    monkeypatch.setenv("HOME", str(home))
    dest = tmp_path / "dest"
    dest.mkdir()

    result = await literally(LocalHost().get([Path("~/app[1].log")], dest))

    assert result.status is Status.Success, result.msg
    assert list(result.value) == [Path("~/app[1].log")]
    assert [p.name for p in dest.iterdir()] == ["app[1].log"]


def test_keep_home_escapes_all_but_the_leading_tilde():
    assert keep_home("~/drop[1]/*") == "~/drop\\[1]/\\*"
    assert keep_home("~deploy/x?") == "~deploy/x\\?"
    assert keep_home("/srv/a*") == "/srv/a\\*"
    assert keep_home("~0/x") == "\\~0/x"


def test_otto_own_paths_on_a_host_with_no_shell_go_as_written():
    """Refused only for a caller's path read as the shell would; otto's own go as they did."""
    from otto.host.remote_path import literal_paths

    with literal_paths():
        refuse_expansion("zephyr1", "get", [Path("~/x"), Path("/RAM:/a*")], why="none")
    refuse_expansion("zephyr1", "get", [Path("*.log")], why="none", expand=False)


@pytest.mark.parametrize("separator", ["\n", "\r", "\x0b", "\x1c", "\x85", "\u2028"])
@pytest.mark.asyncio
async def test_a_match_holding_any_line_separator_is_read_back_whole(
    tmp_path: Path, separator: str
):
    """``x<sep>b.log`` is one file, never ``x`` and ``b.log``, two other files that exist."""
    src = tmp_path / "src"
    _files(src, f"x{separator}b.log", "x", "b.log")
    dest = tmp_path / "dest"
    dest.mkdir()

    result = await LocalHost().get([src / "x*b.log"], dest)

    assert result.status is Status.Success, result.msg
    assert list(result.value) == [src / f"x{separator}b.log"]
    assert [p.name for p in dest.iterdir()] == [f"x{separator}b.log"]


def test_an_answer_that_is_not_whole_is_never_guessed_at():
    m = "otto-expansion:"
    assert decode_answer("") is None
    assert decode_answer("0000000 000\n0000001\n") is None, "no marker"
    assert decode_answer(f"{m}0000000 057 141\n0000002\n") is None, "no closing NUL"
    assert decode_answer(f"{m}0000000 000 057 141 000\n") is None, "no closing offset"
    assert decode_answer(f"{m}0000000 000\n0000003\n") is None, "a closing offset that lies"
    assert decode_answer(f"{m}0000000 000 400\n0000002\n") is None, "not a byte"
    assert decode_answer("sh: od: not found") is None
    assert decode_answer(f"motd\n{m}0000000 000 057 141 000\n0000004\n") == ["", "/a"]


def test_an_escaped_slash_is_a_slash(tmp_path: Path):
    """``\\/usr/*`` is absolute to the shell: it never enters the base."""
    _files(tmp_path, "a.log")
    gone = str(tmp_path / "gone")

    assert _answer(expansion_command(f"\\{tmp_path}/*.log", base=gone)) == [
        "",
        f"{tmp_path}/a.log",
    ]


@pytest.mark.asyncio
async def test_a_recursive_get_sends_a_no_expand_tilde_as_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """``--no-expand ~/x`` is the directory ``./~/x``, read once: never the home's ``x``."""
    home = tmp_path / "home"
    _files(home / "x", "home.txt")
    work = tmp_path / "work"
    _files(work / "~" / "x", "literal.txt")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.chdir(work)
    dest = tmp_path / "dest"
    dest.mkdir()

    result = await LocalHost().get([Path("~/x")], dest, recursive=True, expand=False)

    assert result.status is Status.Success, result.msg
    assert [p.name for p in (dest / "x").iterdir()] == ["literal.txt"]


@pytest.mark.asyncio
async def test_a_working_directory_holding_a_newline_is_read_back_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """The relative match is made absolute with ``$PWD``; its newline is part of the name."""
    work = tmp_path / "a\nb"
    _files(work, "c.log")
    monkeypatch.chdir(work)
    dest = tmp_path / "dest"
    dest.mkdir()

    result = await LocalHost().get([Path("*.log")], dest)

    assert result.status is Status.Success, result.msg
    assert list(result.value) == [work / "c.log"]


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


def test_an_absolute_pattern_never_enters_the_base(tmp_path: Path):
    """An unreadable or missing home must not block ``/var/log/*.log``."""
    _files(tmp_path, "a.log")
    gone = str(tmp_path / "gone")

    assert _answer(expansion_command(f"{tmp_path}/*.log", base=gone)) == [
        "",
        f"{tmp_path}/a.log",
    ]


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

    monkeypatch.setattr("otto.host.host.exec_own", no_command)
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
    from otto.host.element import Element
    from otto.host.login_proxy import Cred
    from otto.host.unix_host import UnixHost
    from otto.logger.mode import LogMode

    def make(**fields):
        host = UnixHost(
            ip="10.0.0.1",
            element=Element(name="box"),
            creds=[Cred(login="user", password="pass")],
            log=LogMode.QUIET,
            **fields,
        )
        recorder = _Recorder()
        monkeypatch.setattr("otto.host.host.exec_own", recorder.exec_own)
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

    plain = await host.put([src], Path())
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


@pytest.mark.parametrize("how", ["expand", "no-expand", "otto's own"])
@pytest.mark.asyncio
async def test_unix_put_reads_a_default_dest_dir_home_as_the_home(
    unix, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str
):
    """``default_dest_dir = "~/drop[1]"`` is the home's ``drop[1]``, however the call is read."""
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    host, recorder = unix(default_dest_dir=Path("~/drop[1]"))
    src = tmp_path / "f.txt"
    src.write_text("x")

    if how == "otto's own":
        result = await literally(host.put([src], Path("sub")))
    else:
        result = await host.put([src], Path("sub"), expand=how == "expand")

    assert result.is_ok, result.msg
    assert recorder.dests == [home / "drop[1]" / "sub"]


@pytest.mark.asyncio
async def test_unix_get_expands_as_the_transfer_user(
    unix, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """The glob is matched as ``deploy``, before ``get`` chooses whether to elevate.

    The elevated route (``elevates_now``) is held off so the expanded sources reach
    the recorded transfer directly; expansion runs ahead of that choice either way.
    """

    async def direct(_host, _user):
        return False

    monkeypatch.setattr("otto.host.elevated_transfer.elevates_now", direct)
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
    object.__setattr__(host, "_scope_key", object())
    object.__setattr__(host, "_switched_user", None)

    await DockerContainerHost.put(host, [Path("f")], Path("~/cfg"))
    await DockerContainerHost.put(host, [Path("f")], Path("~/cfg"), user="app")

    assert seen == [(Path("~/cfg"), "svc", "/"), (Path("~/cfg"), "app", "/")]


@pytest.mark.parametrize("expand", [True, False])
@pytest.mark.asyncio
async def test_unix_scp_receives_a_tilde_already_expanded_or_quoted_as_written(
    unix, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, expand: bool
):
    """End to end over scp: the login shell is never left a bare ``~`` to expand.

    Expanded, ``~/core`` reaches ``scp -f``/``scp -t`` as the home's absolute path;
    with ``expand=False`` it is the quoted literal ``~/core``, as over sftp.
    """
    import shlex
    from typing import Any
    from unittest.mock import AsyncMock

    import asyncssh

    from otto.host.options import ScpOptions
    from otto.host.transfer.scp import ScpFileTransfer

    home = tmp_path / "home"
    _files(home, "core")
    monkeypatch.setenv("HOME", str(home))
    host, _recorder = unix()
    sent: list[str] = []

    async def fake_scp(src: Any, dst: Any, **_kw: Any) -> None:
        remote = src if isinstance(src, tuple) else dst
        sent.append(remote[1])

    class _Conns:
        async def ssh(self) -> object:
            return object()

    monkeypatch.setattr(asyncssh, "scp", fake_scp)
    scp = ScpFileTransfer(
        connections=_Conns(),  # type: ignore[arg-type]
        name="box",
        exec_cmd=AsyncMock(),
        scp_options=ScpOptions(),
        userland=None,
    )
    monkeypatch.setattr(host, "_transfer_for", lambda user: scp)
    src = tmp_path / "up.txt"
    src.write_text("x")
    dest = tmp_path / "dest"
    dest.mkdir()

    got = await host.get([Path("~/core")], dest, show_progress=False, expand=expand)
    put = await host.put([src], Path("~/core"), show_progress=False, expand=expand)

    assert got.is_ok, got.msg
    assert put.is_ok, put.msg
    expected = str(home / "core") if expand else "~/core"
    assert [shlex.split(text) for text in sent] == [[expected], [f"{expected}/up.txt"]]
    assert all(not text.startswith("~") for text in sent)


@pytest.mark.parametrize(
    ("pattern", "portable"),
    [
        (r"/x/a\*?.log", "/x/a[*]?.log"),
        (r"/x/q\?*", "/x/q[?]*"),
        (r"\[1]*", "[[]1]*"),
        (r"/x/\a*", "/x/a*"),
        ("[!a]*.log", "[!a]*.log"),
        ("[]a]*", "[]a]*"),
        ("a[b/c*", "a[[]b/c*"),
        ("*.log", "*.log"),
    ],
)
def test_a_glob_escape_is_respelled_as_every_shell_reads_it(pattern: str, portable: str):
    """BusyBox ash up to 1.28 ignores ``\\*`` in a pattern from a variable; ``[*]`` it reads."""
    from otto.host.remote_path import _portable_glob

    assert _portable_glob(pattern) == portable


@pytest.mark.parametrize("pattern", [r"/x/b\\x*", r"/x/[a\]]*", "/x/a*\\"])
def test_a_glob_no_shell_spelling_agrees_on_is_refused(pattern: str):
    from otto.host.remote_path import UnportablePatternError, expansion_command

    with pytest.raises(UnportablePatternError):
        expansion_command(pattern)


@pytest.mark.asyncio
async def test_an_unportable_glob_source_is_an_error_entry_naming_no_expand(tmp_path: Path):
    _files(tmp_path, "b\\x1.log", "ok.log")
    dest = tmp_path / "dest"
    dest.mkdir()
    bad = Path(f"{tmp_path}/b\\\\x*")

    result = await LocalHost().get([bad, tmp_path / "ok*"], dest)

    assert result.status is Status.Error
    assert "--no-expand" in result.value[bad].msg
    assert (dest / "ok.log").exists(), "the other source still transfers"
