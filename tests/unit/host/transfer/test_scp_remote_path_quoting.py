"""scp hands the remote path to the far side's login shell; otto quotes it (#1671).

asyncssh builds the remote command as ``b"scp -f " + path`` / ``b"scp -t " +
path`` without quoting, and sshd runs that through the login shell. A space
split the path in two and a ``;`` ran the rest as a command. The remote side is
now quoted by ``otto.host.transfer.scp._scp_remote_operand``, as nc, shell
and the chmod step already quote theirs, except for a leading ``~`` /
``~name``, which the shell still expands to a home directory.
"""

import shlex
import shutil
import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import asyncssh
import pytest

from otto.host.options import ScpOptions
from otto.host.transfer.scp import ScpFileTransfer, _scp_remote_operand
from otto.utils import Status

AWKWARD = [
    "/x/a b.txt",
    "/x/remote;touch /x/INJECTED",
    "/x/$(id)",
    "/x/*.log",
    "/x/$HOME",
    "/x/{a,b}",
]


class _Connections:
    def __init__(self) -> None:
        self.conn = object()

    async def ssh(self) -> object:
        return self.conn


def _backend(monkeypatch: pytest.MonkeyPatch, calls: list[tuple[Any, ...]]) -> ScpFileTransfer:
    async def fake_scp(*args: Any, **_kwargs: Any) -> None:
        calls.append(args)

    monkeypatch.setattr(asyncssh, "scp", fake_scp)
    return ScpFileTransfer(
        connections=_Connections(),  # type: ignore[arg-type]
        name="dut",
        exec_cmd=AsyncMock(),
        scp_options=ScpOptions(),
        userland=None,
    )


def _assert_one_quoted_word(sent: str | bytes, remote: str) -> None:
    """The path asyncssh appends to ``scp -f``/``scp -t`` is one quoted shell word.

    Every :data:`AWKWARD` path holds a character the shell splits, runs or
    expands, so it must reach the far side quoted (changed) and still read
    back, as one word, to the path the caller named.
    """
    text = sent.decode() if isinstance(sent, bytes) else sent
    assert text != remote
    assert shlex.split(text) == [remote]


@pytest.mark.asyncio
@pytest.mark.parametrize("remote", AWKWARD)
async def test_get_quotes_the_remote_source(monkeypatch, tmp_path: Path, remote: str):
    calls: list[tuple[Any, ...]] = []
    backend = _backend(monkeypatch, calls)

    result = await backend.get_files(
        src_files=[Path(remote)], dest_dir=tmp_path, show_progress=False
    )

    assert result.status == Status.Success
    (_conn, sent), local = calls[0]
    _assert_one_quoted_word(sent, remote)
    assert local == tmp_path / Path(remote).name


@pytest.mark.asyncio
@pytest.mark.parametrize("remote", AWKWARD)
async def test_put_quotes_the_remote_destination(monkeypatch, tmp_path: Path, remote: str):
    calls: list[tuple[Any, ...]] = []
    backend = _backend(monkeypatch, calls)
    src = tmp_path / "up.txt"
    src.write_text("up\n")

    result = await backend.put_files(src_files=[src], dest_dir=Path(remote), show_progress=False)

    assert result.status == Status.Success
    local, (_conn, sent) = calls[0]
    assert local == str(src)
    _assert_one_quoted_word(sent, str(Path(remote) / "up.txt"))
    assert result.value[src].value == Path(remote) / "up.txt"


HOSTILE_TAILS = ["a b.txt", "x;touch INJECTED", "$(id)", "-rf", "*.log", "$HOME", "{a,b}", "it's"]


@pytest.mark.parametrize(
    ("remote", "expected"),
    [
        ("~", "~"),
        ("~/", "~"),
        ("~/core", "~/core"),
        ("~/drop/sub dir", "~/'drop/sub dir'"),
        ("~root/x;y", "~root/'x;y'"),
        ("~my.user-1", "~my.user-1"),
        ("~/-rf", "~/-rf"),
    ],
)
def test_a_leading_tilde_stays_outside_the_quotes(remote: str, expected: str):
    assert _scp_remote_operand(remote) == expected


@pytest.mark.parametrize(
    "remote",
    ["~$(id)/x", "~;touch x", "~-x/y", "~a b/c", "x/~/y", "-~/x", "~`id`", "~\n", "~root\n"],
)
def test_a_tilde_that_is_not_a_plain_user_prefix_is_quoted_whole(remote: str):
    """Only ``~`` or ``~name`` followed by ``/`` or the end is left to the shell."""
    sent = _scp_remote_operand(remote)
    words = shlex.split(sent)
    assert len(words) == 1
    assert words[0] in (remote, f"./{remote}")


@pytest.mark.skipif(shutil.which("sh") is None, reason="needs a POSIX sh")
@pytest.mark.parametrize("tail", HOSTILE_TAILS)
@pytest.mark.parametrize("prefix", ["~/", "/x/"])
def test_the_login_shell_reads_one_path_with_only_the_tilde_expanded(
    tmp_path: Path, prefix: str, tail: str
):
    """What sshd's login shell makes of the operand: one word, home expanded, nothing else run."""
    home = tmp_path / "home"
    sent = _scp_remote_operand(prefix + tail)
    out = subprocess.run(
        ["sh", "-c", f"printf '%s\n' {sent}"],
        cwd=tmp_path,
        env={"HOME": str(home), "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    expected = (f"{home}/" if prefix == "~/" else prefix) + tail
    assert out.splitlines() == [expected]
    assert not (tmp_path / "INJECTED").exists()


@pytest.mark.asyncio
async def test_a_tilde_destination_and_source_reach_scp_unquoted(monkeypatch, tmp_path: Path):
    """``default_dest_dir = "~/drop"`` and ``get('~/core')`` still name the home directory."""
    calls: list[tuple[Any, ...]] = []
    backend = _backend(monkeypatch, calls)
    src = tmp_path / "up.txt"
    src.write_text("up\n")

    put = await backend.put_files(src_files=[src], dest_dir=Path("~/drop"), show_progress=False)
    got = await backend.get_files(
        src_files=[Path("~/core")], dest_dir=tmp_path, show_progress=False
    )

    assert put.status == Status.Success
    assert got.status == Status.Success
    assert calls[0][1][1] == "~/drop/up.txt"
    assert calls[1][0][1] == "~/core"
