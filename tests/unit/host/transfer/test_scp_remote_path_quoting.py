"""scp hands the remote path to the far side's login shell; otto quotes it (#1671).

asyncssh builds the remote command as ``b"scp -f " + path`` / ``b"scp -t " +
path`` without quoting, and sshd runs that through the login shell. A space
split the path in two and a ``;`` ran the rest as a command. The remote side is
now passed through :func:`~otto.host.shell_quote.path_operand`, as nc, shell
and the chmod step already do.
"""

import shlex
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import asyncssh
import pytest

from otto.host.options import ScpOptions
from otto.host.transfer.scp import ScpFileTransfer
from otto.utils import Status

AWKWARD = ["/x/a b.txt", "/x/remote;touch /x/INJECTED", "/x/$(id)", "~/x", "/x/*.log"]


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
    assert local == tmp_path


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
    _assert_one_quoted_word(sent, remote)
    assert result.value[src].value == Path(remote) / "up.txt"
