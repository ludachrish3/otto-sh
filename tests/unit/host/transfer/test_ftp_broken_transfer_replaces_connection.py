"""An ftp transfer that breaks off leaves the next one a connection in step.

aioftp reads a transfer's final reply only when its stream is left without an
exception. Left by one, the reply stays unread, and every later command on that
control connection reads the reply of the command before it. These tests drive
otto's real ftp backend and its real ``ConnectionManager`` against a REAL
in-process ``aioftp.Server``: a transfer is cancelled, or fails part-way, and
the ones after it must succeed. A refusal the server answered in full leaves
nothing unread, and its connection must be kept.
"""

import asyncio
import io
import traceback
import warnings
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import aioftp
import pytest
import pytest_asyncio
from typing_extensions import override

from otto.host.connections import ConnectionManager
from otto.host.login_proxy import Cred
from otto.host.options import FtpOptions
from otto.host.transfer.ftp import _CallConnection, _FtpFileTransfer
from otto.utils import Status
from tests._fixtures.ftp_server import (
    OneFtpClient,
    collect_garbage,
    ftp_server,
    leaked_sockets,
)

show_progress_modes = pytest.mark.parametrize("show_progress", [False, True], ids=["bare", "bar"])

# More than the loopback's socket buffers hold, so a transfer of it is still
# moving blocks when its first one has been reported.
_MANY_BLOCKS = 16 * 1024 * 1024


# A transfer's final reply is read by a command that sends nothing.
FINAL_REPLY = ""


class _Dut:
    """Otto's ftp backend over its own connection manager, and the served directory."""

    def __init__(
        self, server: aioftp.Server, manager: ConnectionManager, root: Path, local: Path
    ) -> None:
        self.server = server
        self.manager = manager
        self.root = root
        self.local = local
        self.backend = _FtpFileTransfer(connections=manager, name="dut", exec_cmd=AsyncMock())

    async def put(
        self, *names: str, on_block: Callable[[], None] | None = None, into: str = "/"
    ) -> dict[str, Any]:
        moved = await self.backend.run_put(
            [self.local / name for name in names],
            Path(into),
            progress_factory=_reporting(on_block),
            concurrent=False,
        )
        return {src.name: result for src, result in moved.items()}

    async def get(self, *names: str, on_block: Callable[[], None] | None = None) -> dict[str, Any]:
        moved = await self.backend.run_get(
            [Path("/") / name for name in names],
            self.local,
            progress_factory=_reporting(on_block),
            concurrent=False,
        )
        return {src.name: result for src, result in moved.items()}

    def answer_once(self, verb: str, reply: bytes, *, then_close: bool = False) -> None:
        """Have the server answer the next *verb* with *reply*, as written."""
        served = self.server.commands_mapping.get(verb)

        async def answer(connection: Any, _rest: Any) -> bool:
            if served is None:
                del self.server.commands_mapping[verb]
            else:
                self.server.commands_mapping[verb] = served
            await connection.command_connection.write(reply)
            return not then_close

        self.server.commands_mapping[verb] = answer

    async def assert_replaced(self, broken: aioftp.Client) -> None:
        """Another client is handed out, and a put and a get work over it."""
        assert await self.manager.ftp() is not broken
        await self.assert_in_step()

    async def assert_kept(self, client: aioftp.Client) -> None:
        """*client* is still the one handed out, and a put and a get work over it."""
        assert await self.manager.ftp() is client
        await self.assert_in_step()
        assert await self.manager.ftp() is client

    async def assert_in_step(self) -> None:
        """A put, then a get of the same bytes, over whatever connection is current."""
        source = self.local / "after.bin"
        source.write_bytes(b"after" * 5000)
        put = await self.put("after.bin")
        assert put["after.bin"].status is Status.Success, put["after.bin"].msg
        source.unlink()
        got = await self.get("after.bin")
        assert got["after.bin"].status is Status.Success, got["after.bin"].msg
        assert source.read_bytes() == b"after" * 5000


def _reporting(on_block: Callable[[], None] | None) -> Any:
    return None if on_block is None else (lambda: lambda *_args: on_block())


def _manager(port: int) -> ConnectionManager:
    return ConnectionManager(
        ip="127.0.0.1",
        creds=[Cred(login="u", password="p")],
        term="ssh",
        name="dut",
        ftp_options=FtpOptions(port=port),
        host_id="dut",
    )


@contextmanager
def _no_socket_leaks() -> Iterator[None]:
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        yield
        collect_garbage()
    assert leaked_sockets(caught) == []


def _cancel_this_task() -> None:
    task = asyncio.current_task()
    assert task is not None
    task.cancel()


@pytest_asyncio.fixture
async def dut(tmp_path: Path) -> AsyncIterator[_Dut]:
    """The backend against a live server; no test here may leave a socket unclosed."""
    root, local = tmp_path / "served", tmp_path / "local"
    root.mkdir()
    local.mkdir()
    with _no_socket_leaks():
        async with ftp_server(root) as server:
            manager = _manager(server.server_port)
            yield _Dut(server, manager, root, local)
            await manager.close()


@pytest.mark.parametrize("size", [_MANY_BLOCKS, 20], ids=["blocks-moving", "last-block-moved"])
@pytest.mark.asyncio
async def test_transfers_after_a_cancelled_put_succeed(dut: _Dut, size: int) -> None:
    (dut.local / "big.bin").write_bytes(b"x" * size)

    client = await dut.manager.ftp()

    with pytest.raises(asyncio.CancelledError):
        await asyncio.create_task(dut.put("big.bin", on_block=_cancel_this_task))

    await dut.assert_replaced(client)


@pytest.mark.parametrize("size", [_MANY_BLOCKS, 20], ids=["blocks-moving", "last-block-moved"])
@pytest.mark.asyncio
async def test_transfers_after_a_cancelled_get_succeed(dut: _Dut, size: int) -> None:
    (dut.root / "big.bin").write_bytes(b"x" * size)

    client = await dut.manager.ftp()

    with pytest.raises(asyncio.CancelledError):
        await asyncio.create_task(dut.get("big.bin", on_block=_cancel_this_task))

    assert list(dut.local.iterdir()) == [], "a cancelled get leaves nothing behind"
    await dut.assert_replaced(client)


@pytest.mark.parametrize(
    ("direction", "verb"),
    [
        *(("put", verb) for verb in ("TYPE", "EPSV", "STOR", FINAL_REPLY)),
        *(("get", verb) for verb in ("SIZE", "TYPE", "EPSV", "RETR", FINAL_REPLY)),
    ],
)
@pytest.mark.asyncio
async def test_transfers_after_one_cancelled_awaiting_a_reply_succeed(
    dut: _Dut, monkeypatch: pytest.MonkeyPatch, direction: str, verb: str
) -> None:
    """The command is sent and the task cancelled before its reply is read."""
    (dut.local / "file.bin").write_bytes(b"x" * 20)
    (dut.root / "file.bin").write_bytes(b"x" * 20)
    client = await dut.manager.ftp()
    command = client.command
    pending = [verb]

    async def cancelled_at_verb(line: str | None = None, *args: Any, **kwargs: Any) -> Any:
        if pending and (line is None if verb == FINAL_REPLY else (line or "").startswith(verb)):
            pending.clear()
            # Delivered at the task's next suspension. aioftp's `stream.write`
            # hands the whole line to the transport before it can suspend (its
            # drain), so the command is sent and the reply is what is not read.
            _cancel_this_task()
            if line is None:
                # The final reply may be here already, and reading a line that
                # is here does not suspend: suspend before it is read.
                await asyncio.sleep(0)
        return await command(line, *args, **kwargs)

    monkeypatch.setattr(client, "command", cancelled_at_verb)
    move = dut.put if direction == "put" else dut.get

    with pytest.raises(asyncio.CancelledError):
        await asyncio.create_task(move("file.bin", on_block=lambda: None))

    await dut.assert_replaced(client)


@pytest.mark.asyncio
async def test_files_after_one_whose_size_reply_came_too_late_land(
    dut: _Dut, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A socket timeout on SIZE leaves its reply to come, like any other command's."""
    for name in ("late.bin", "next.bin"):
        (dut.root / name).write_bytes(b"x" * 20)
    client = await dut.manager.ftp()
    command = client.command
    pending = ["SIZE"]

    async def times_out_on_size(line: str | None = None, *args: Any, **kwargs: Any) -> Any:
        if line is not None and pending and line.startswith("SIZE"):
            pending.clear()
            await command(line)  # sent, and its reply not read
            raise asyncio.TimeoutError
        return await command(line, *args, **kwargs)

    monkeypatch.setattr(client, "command", times_out_on_size)

    got = await dut.get("late.bin", "next.bin", on_block=lambda: None)

    assert got["late.bin"].status is Status.Error
    assert got["next.bin"].status is Status.Success, got["next.bin"].msg
    await dut.assert_replaced(client)


@pytest.mark.asyncio
async def test_a_transfer_waiting_behind_a_cancelled_one_succeeds(dut: _Dut) -> None:
    """Two calls overlap on one host; the second starts while the first still has the client."""
    (dut.local / "big.bin").write_bytes(b"x" * _MANY_BLOCKS)
    (dut.local / "waiting.bin").write_bytes(b"w" * 20)
    await dut.manager.ftp()

    first = asyncio.create_task(dut.put("big.bin", on_block=_cancel_this_task))
    second = asyncio.create_task(dut.put("waiting.bin"))
    with pytest.raises(asyncio.CancelledError):
        await first
    landed = await second

    assert landed["waiting.bin"].status is Status.Success, landed["waiting.bin"].msg


class _ReadFails(io.BufferedReader):
    """A source that yields its first block and fails on the second."""

    def __init__(self, path: Path) -> None:
        super().__init__(io.FileIO(path))
        self._reads = 0

    @override
    def read(self, size: int | None = -1, /) -> bytes:
        self._reads += 1
        if self._reads > 1:
            raise OSError("local read failed")
        return super().read(size)


class _WriteFails(io.BufferedWriter):
    """A destination that takes its first block and fails on the second."""

    def __init__(self, path: Path) -> None:
        super().__init__(io.FileIO(path, "x"))
        self._writes = 0

    @override
    def write(self, data: Any, /) -> int:
        self._writes += 1
        if self._writes > 1:
            raise OSError("local write failed")
        return super().write(data)


def _open_first_as(
    monkeypatch: pytest.MonkeyPatch, wanted: str, broken: Callable[[Path], Any]
) -> None:
    """Make the FIRST file opened with *wanted* the *broken* one."""
    real_open = Path.open
    pending = [broken]

    def opened(self: Path, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        if mode == wanted and pending:
            return pending.pop()(self)
        return real_open(self, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", opened)


@show_progress_modes
@pytest.mark.asyncio
async def test_files_after_one_whose_local_read_fails_still_land(
    dut: _Dut, monkeypatch: pytest.MonkeyPatch, show_progress: bool
) -> None:
    for name in ("broken.bin", "next.bin"):
        (dut.local / name).write_bytes(b"x" * 50_000)
    on_block = (lambda: None) if show_progress else None

    with monkeypatch.context() as patched:
        _open_first_as(patched, "rb", _ReadFails)
        put = await dut.put("broken.bin", "next.bin", on_block=on_block)

    assert put["broken.bin"].status is Status.Error
    assert "local read failed" in put["broken.bin"].msg
    assert put["next.bin"].status is Status.Success, put["next.bin"].msg
    assert (dut.root / "next.bin").read_bytes() == b"x" * 50_000
    await dut.assert_in_step()


@show_progress_modes
@pytest.mark.asyncio
async def test_files_after_one_whose_local_write_fails_still_land(
    dut: _Dut, monkeypatch: pytest.MonkeyPatch, show_progress: bool
) -> None:
    for name in ("broken.bin", "next.bin"):
        (dut.root / name).write_bytes(b"x" * 50_000)
    on_block = (lambda: None) if show_progress else None

    with monkeypatch.context() as patched:
        _open_first_as(patched, "xb", _WriteFails)
        got = await dut.get("broken.bin", "next.bin", on_block=on_block)

    assert got["broken.bin"].status is Status.Error
    assert "local write failed" in got["broken.bin"].msg
    assert got["next.bin"].status is Status.Success, got["next.bin"].msg
    assert [p.name for p in dut.local.iterdir()] == ["next.bin"]
    await dut.assert_in_step()


@pytest.mark.asyncio
async def test_a_connection_that_cannot_be_reopened_fails_the_later_files_only(
    dut: _Dut, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A lost reconnect is the later file's failure in this call, and raises from the next."""
    for name in ("broken.bin", "next.bin"):
        (dut.local / name).write_bytes(b"x" * 50_000)
    client = await dut.manager.ftp()

    async def refuse(*_args: Any) -> None:
        raise ConnectionRefusedError("no more connections")

    monkeypatch.setattr(type(client), "connect", refuse)
    with monkeypatch.context() as patched:
        _open_first_as(patched, "rb", _ReadFails)
        put = await dut.put("broken.bin", "next.bin")

    assert "local read failed" in put["broken.bin"].msg
    assert put["next.bin"].status is Status.Error
    assert "no more connections" in put["next.bin"].msg
    with pytest.raises(ConnectionRefusedError):
        await dut.put("next.bin")


@show_progress_modes
@pytest.mark.asyncio
async def test_a_refused_transfer_keeps_its_connection(dut: _Dut, show_progress: bool) -> None:
    (dut.local / "file.bin").write_bytes(b"x" * 20)
    client = await dut.manager.ftp()
    on_block = (lambda: None) if show_progress else None

    put = await dut.put("file.bin", on_block=on_block, into="/absent")
    got = await dut.get("absent.bin", on_block=on_block)

    assert "cannot write /absent/file.bin" in put["file.bin"].msg
    assert "the server refused to send it" in got["absent.bin"].msg
    await dut.assert_kept(client)


@pytest.mark.parametrize("verb", ["size", "type", "stor"])
@pytest.mark.parametrize("code", ["421", "530"])
@pytest.mark.asyncio
async def test_a_reply_that_ends_the_session_replaces_the_connection(
    dut: _Dut, code: str, verb: str
) -> None:
    """421: the server is closing the connection. 530: it no longer holds us logged in."""
    for name in ("cut.bin", "next.bin"):
        (dut.local / name).write_bytes(b"x" * 20)
        (dut.root / name).write_bytes(b"x" * 20)
    client = await dut.manager.ftp()
    dut.answer_once(verb, f"{code} session over\r\n".encode(), then_close=code == "421")
    move = dut.get if verb == "size" else dut.put

    moved = await move("cut.bin", "next.bin", on_block=lambda: None)

    assert code in moved["cut.bin"].msg
    assert moved["next.bin"].status is Status.Success, moved["next.bin"].msg
    await dut.assert_replaced(client)


@pytest.mark.asyncio
async def test_a_reply_cut_short_by_another_code_replaces_the_connection(dut: _Dut) -> None:
    """The continuation carries another code: where that reply ends is not known."""
    (dut.root / "file.bin").write_bytes(b"x" * 20)
    client = await dut.manager.ftp()
    dut.answer_once("retr", b"550-no\r\n226 done\r\n550 such file\r\n")

    got = await dut.get("file.bin")

    assert got["file.bin"].status is Status.Error
    await dut.assert_replaced(client)


@pytest.mark.asyncio
async def test_a_refusal_of_several_lines_keeps_the_connection(dut: _Dut) -> None:
    (dut.root / "file.bin").write_bytes(b"x" * 20)
    client = await dut.manager.ftp()
    dut.answer_once("retr", b"550-no\r\n550 such file\r\n")

    got = await dut.get("file.bin")

    assert "550" in got["file.bin"].msg
    await dut.assert_kept(client)


@pytest.mark.parametrize("direction", ["put", "get"])
@pytest.mark.asyncio
async def test_a_status_error_from_a_progress_handler_replaces_the_connection(
    dut: _Dut, direction: str
) -> None:
    """It has the type of a server's answer, and this transfer's own is still unread."""
    (dut.local / "file.bin").write_bytes(b"x" * 20)
    (dut.root / "file.bin").write_bytes(b"x" * 20)
    client = await dut.manager.ftp()

    def refuse() -> None:
        raise aioftp.StatusCodeError(aioftp.Code("2xx"), aioftp.Code("550"), ["from elsewhere"])

    move = dut.put if direction == "put" else dut.get
    moved = await move("file.bin", on_block=refuse)

    assert "from elsewhere" in moved["file.bin"].msg
    await dut.assert_replaced(client)


@pytest.mark.asyncio
async def test_an_error_final_reply_keeps_the_connection(dut: _Dut) -> None:
    (dut.local / "file.bin").write_bytes(b"x" * 20)
    client = await dut.manager.ftp()
    stor = dut.server.commands_mapping["stor"]

    async def disk_full(connection: Any, _rest: Any) -> bool:
        dut.server.commands_mapping["stor"] = stor
        control = connection.command_connection
        await control.write(b"150 go\r\n")
        data = await connection.future.data_connection
        del connection.data_connection
        while await data.read(8192):
            pass
        data.close()
        await control.write(b"552 disk full\r\n")
        return True

    dut.server.commands_mapping["stor"] = disk_full

    put = await dut.put("file.bin")

    assert "cannot write /file.bin" in put["file.bin"].msg
    assert "552" in put["file.bin"].msg
    await dut.assert_kept(client)


@pytest.mark.asyncio
async def test_a_size_that_is_not_a_number_is_no_size(dut: _Dut) -> None:
    (dut.root / "file.bin").write_bytes(b"x" * 20)
    client = await dut.manager.ftp()
    dut.answer_once("size", b"213 unknown\r\n")

    got = await dut.get("file.bin", on_block=lambda: None)

    assert got["file.bin"].status is Status.Success, got["file.bin"].msg
    await dut.assert_kept(client)


@pytest.mark.parametrize(
    "reply", [b"213 \xff\xfe\r\n", b"213 " + b"9" * 200_000 + b"\r\n"], ids=["bytes", "oversized"]
)
@pytest.mark.asyncio
async def test_a_size_reply_that_cannot_be_read_replaces_the_connection(
    dut: _Dut, reply: bytes
) -> None:
    for name in ("file.bin", "next.bin"):
        (dut.root / name).write_bytes(b"x" * 20)
    client = await dut.manager.ftp()
    dut.answer_once("size", reply)

    got = await dut.get("file.bin", "next.bin", on_block=lambda: None)

    assert got["file.bin"].status is Status.Error
    assert got["next.bin"].status is Status.Success, got["next.bin"].msg
    await dut.assert_replaced(client)


@pytest.mark.asyncio
async def test_a_put_refused_by_name_keeps_the_connection(dut: _Dut) -> None:
    """553, what vsftpd says of a name it may not write; the in-process server says 550."""
    (dut.local / "file.bin").write_bytes(b"x" * 20)
    client = await dut.manager.ftp()
    dut.answer_once("stor", b"553 Could not create file.\r\n")

    put = await dut.put("file.bin")

    assert "cannot write /file.bin" in put["file.bin"].msg
    assert "553" in put["file.bin"].msg
    await dut.assert_kept(client)


class _SourceCloseFails(io.BufferedReader):
    """A source whose close fails."""

    def __init__(self, path: Path) -> None:
        super().__init__(io.FileIO(path))

    @override
    def close(self) -> None:
        if not self.closed:
            super().close()
            raise OSError("local close failed")


class _CloseFails(io.BufferedWriter):
    """A destination whose close, which writes what is buffered, fails."""

    def __init__(self, path: Path) -> None:
        super().__init__(io.FileIO(path, "x"))

    @override
    def close(self) -> None:
        if not self.closed:
            super().close()
            raise OSError("local close failed")


@pytest.mark.parametrize("cleanup", ["unlink", "close"])
@pytest.mark.asyncio
async def test_a_failing_cleanup_does_not_hide_the_cancel_of_a_get(
    dut: _Dut, monkeypatch: pytest.MonkeyPatch, cleanup: str
) -> None:
    (dut.root / "big.bin").write_bytes(b"x" * _MANY_BLOCKS)
    client = await dut.manager.ftp()

    def refuse(*_args: Any, **_kwargs: Any) -> None:
        raise PermissionError("local unlink failed")

    with monkeypatch.context() as patched:
        if cleanup == "unlink":
            patched.setattr(Path, "unlink", refuse)
        else:
            _open_first_as(patched, "xb", _CloseFails)
        with pytest.raises(asyncio.CancelledError):
            await asyncio.create_task(dut.get("big.bin", on_block=_cancel_this_task))

    await dut.assert_replaced(client)


@pytest.mark.asyncio
async def test_a_failing_close_of_the_source_does_not_hide_the_cancel_of_a_put(
    dut: _Dut, monkeypatch: pytest.MonkeyPatch
) -> None:
    (dut.local / "big.bin").write_bytes(b"x" * _MANY_BLOCKS)
    client = await dut.manager.ftp()

    with monkeypatch.context() as patched:
        _open_first_as(patched, "rb", _SourceCloseFails)
        with pytest.raises(asyncio.CancelledError):
            await asyncio.create_task(dut.put("big.bin", on_block=_cancel_this_task))

    await dut.assert_replaced(client)


@pytest.mark.asyncio
async def test_a_get_whose_file_cannot_be_closed_is_an_error_and_leaves_nothing(
    dut: _Dut, monkeypatch: pytest.MonkeyPatch
) -> None:
    (dut.root / "file.bin").write_bytes(b"x" * 20)
    client = await dut.manager.ftp()

    with monkeypatch.context() as patched:
        _open_first_as(patched, "xb", _CloseFails)
        got = await dut.get("file.bin")

    assert "local close failed" in got["file.bin"].msg
    assert list(dut.local.iterdir()) == []
    await dut.assert_kept(client)


def _count_connects(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Collect the port of every ftp connect attempted from here on."""
    attempts: list[int] = []
    connect = aioftp.Client.connect

    async def counted(self: aioftp.Client, host: str, port: int = 21) -> list[str]:
        attempts.append(port)
        return await connect(self, host, port)

    monkeypatch.setattr(aioftp.Client, "connect", counted)
    return attempts


@pytest.mark.asyncio
async def test_a_server_gone_mid_call_is_dialled_once_more_and_no_further(
    dut: _Dut, monkeypatch: pytest.MonkeyPatch
) -> None:
    names = [f"{n}.bin" for n in range(5)]
    for name in names:
        (dut.local / name).write_bytes(b"x" * 20)
    client = await dut.manager.ftp()
    command, types = client.command, []

    async def server_gone_at_the_second_file(line: str | None = None, *args: Any, **kw: Any) -> Any:
        if line == "TYPE I":
            types.append(line)
            if len(types) == 2:
                await dut.server.close()
        return await command(line, *args, **kw)

    monkeypatch.setattr(client, "command", server_gone_at_the_second_file)
    attempts = _count_connects(monkeypatch)

    put = await dut.put(*names)

    assert put["0.bin"].status is Status.Success, put["0.bin"].msg
    assert [put[name].status for name in names[1:]] == [Status.Error] * 4
    assert len(attempts) == 1
    told = {put[name].msg.split(": ", 1)[1] for name in names[2:]}
    assert len(told) == 1, "the later files are told the one reconnect's failure"

    with pytest.raises(OSError, match="Connect call failed"):
        await dut.put("0.bin")
    assert len(attempts) == 2, "the next call dials again"


@pytest.mark.parametrize(
    "failure",
    [
        ConnectionRefusedError(111, "Connect call failed"),
        aioftp.StatusCodeError(aioftp.Code("220"), aioftp.Code("421"), [" too many"]),
    ],
    ids=["os-error", "status-error"],
)
@pytest.mark.asyncio
async def test_each_later_file_is_told_the_failed_reconnect_in_a_traceback_of_its_own(
    failure: Exception,
) -> None:
    """Its type and text, and not the tracebacks of the files told before it."""

    class Gone(OneFtpClient):
        async def ftp(self) -> Any:
            raise failure

    connection = _CallConnection(Gone(None), asyncio.Lock())  # ty: ignore[invalid-argument-type]
    told: list[tuple[type[BaseException], str]] = []
    frames: list[int] = []
    for _ in range(5):
        with pytest.raises(type(failure)) as caught:
            async with connection.turn():
                pass
        told.append((type(caught.value), str(caught.value)))
        frames.append(len(list(traceback.walk_tb(caught.value.__traceback__))))

    assert set(told) == {(type(failure), str(failure))}
    assert len(set(frames[1:])) == 1, f"the traceback grows with every file: {frames}"


@pytest.mark.asyncio
async def test_a_call_whose_connections_were_abandoned_opens_no_new_one(
    dut: _Dut, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The manager's owner is gone: a client opened for the later files would have none."""
    for name in ("cut.bin", "next.bin"):
        (dut.local / name).write_bytes(b"x" * _MANY_BLOCKS)
    await dut.manager.ftp()
    attempts = _count_connects(monkeypatch)

    put = await dut.put("cut.bin", "next.bin", on_block=dut.manager.abandon)

    assert put["cut.bin"].status is Status.Error
    assert "closed" in put["next.bin"].msg
    assert attempts == []
    assert not dut.manager.connected


@pytest.mark.parametrize("greeting", [b"421 too many connections\r\n", None], ids=["421", "none"])
@pytest.mark.asyncio
async def test_a_connection_that_never_reaches_login_is_closed(
    monkeypatch: pytest.MonkeyPatch, greeting: bytes | None
) -> None:
    gone = asyncio.Event()

    async def greet(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if greeting is not None:
            writer.write(greeting)
        await reader.read()
        writer.close()
        gone.set()

    if greeting is None:
        command = aioftp.Client.command

        async def cancelled_awaiting_the_greeting(self: aioftp.Client, *args: Any) -> Any:
            _cancel_this_task()
            return await command(self, *args)

        monkeypatch.setattr(aioftp.Client, "command", cancelled_awaiting_the_greeting)

    with _no_socket_leaks():
        server = await asyncio.start_server(greet, "127.0.0.1", 0)
        manager = _manager(server.sockets[0].getsockname()[1])
        with pytest.raises(asyncio.CancelledError if greeting is None else aioftp.StatusCodeError):
            await asyncio.create_task(manager.ftp())
        collect_garbage()
        await asyncio.wait_for(gone.wait(), 10)
        server.close()
        await server.wait_closed()
