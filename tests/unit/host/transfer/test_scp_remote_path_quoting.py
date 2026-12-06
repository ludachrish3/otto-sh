"""scp hands the remote path to the far side's login shell; otto quotes it (#1671).

asyncssh builds the remote command as ``b"scp -f " + path`` / ``b"scp -t " +
path`` without quoting, and sshd runs that through the login shell. A space
split the path in two and a ``;`` ran the rest as a command. The remote side is
now quoted whole, as nc, shell and the chmod step already quote theirs. A
leading ``~`` is quoted too: :mod:`otto.host.remote_path` expands it before the
path reaches a backend (#1722), so one still here was sent as written.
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
from otto.host.transfer.scp import ScpFileTransfer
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


@pytest.mark.asyncio
@pytest.mark.parametrize("remote", ["~", "~/core", "~/drop/sub dir", "~root/x;y", "~/-rf"])
async def test_a_leading_tilde_reaches_scp_quoted_as_written(
    monkeypatch, tmp_path: Path, remote: str
):
    """The backend leaves no ``~`` to the login shell: remote_path already expanded it (#1722).

    A path still holding a leading ``~`` here was sent with ``expand=False``,
    so it names a directory literally called ``~``, as it does over sftp.
    """
    calls: list[tuple[Any, ...]] = []
    backend = _backend(monkeypatch, calls)
    src = tmp_path / "up.txt"
    src.write_text("up\n")

    put = await backend.put_files(src_files=[src], dest_dir=Path(remote), show_progress=False)
    got = await backend.get_files(src_files=[Path(remote)], dest_dir=tmp_path, show_progress=False)

    assert put.status == Status.Success
    assert got.status == Status.Success
    _assert_one_quoted_word(calls[0][1][1], str(Path(remote) / "up.txt"))
    _assert_one_quoted_word(calls[1][0][1], str(Path(remote)))


@pytest.mark.skipif(shutil.which("sh") is None, reason="needs a POSIX sh")
@pytest.mark.parametrize("tail", HOSTILE_TAILS)
@pytest.mark.parametrize("prefix", ["~/", "/x/"])
def test_the_login_shell_reads_one_path_and_expands_nothing(
    monkeypatch, tmp_path: Path, prefix: str, tail: str
):
    """What sshd's login shell makes of the operand scp sends: the path as written, nothing run."""
    import asyncio

    calls: list[tuple[Any, ...]] = []
    backend = _backend(monkeypatch, calls)
    asyncio.run(
        backend.get_files(src_files=[Path(prefix + tail)], dest_dir=tmp_path, show_progress=False)
    )
    (_conn, sent), _local = calls[0]
    home = tmp_path / "home"
    out = subprocess.run(
        ["sh", "-c", f"printf '%s\\n' {sent}"],
        cwd=tmp_path,
        env={"HOME": str(home), "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert out.splitlines() in ([prefix + tail], [f"./{prefix}{tail}"])
    assert not (tmp_path / "INJECTED").exists()
