"""A netcat listener's readiness is timed from its command being typed.

The host's ``spawn_cmd`` returns the listener's task once the command has been
typed, so the session it opens first is not counted inside the readiness
timeout. Without one (the fallback) the task is spawned at once and the open
is counted, which is what the control cases pin.
"""

import asyncio
import contextlib
import re
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

import otto.host.transfer.nc as transfer_mod
from otto.host import UnixHost
from otto.host.element import Element
from otto.host.login_proxy import Cred
from otto.host.transfer import NcFileTransfer
from otto.logger.mode import LogMode
from otto.result import CommandResult
from otto.utils import Status
from tests.unit.host.nc_spawn_support import spawn_once_typed
from tests.unit.host.test_transfer_nc_shared_port import (
    _Bed,
    _FakeWriter,
    _fixed_scan_start,
    _make_ft,
)

# These fakes' listeners run until they are cancelled: no close ends them.
pytestmark = pytest.mark.usefixtures("short_end_by_close_bound")

_READY_TIMEOUT = 0.05
_OPEN = 0.3  # how long the fake session takes to open: longer than the readiness timeout


def _opened_later() -> asyncio.Event:
    """An event the loop sets once the fake session has taken `_OPEN` to open."""
    opened = asyncio.Event()
    asyncio.get_running_loop().call_later(_OPEN, opened.set)
    return opened


class _SlowOpenBed(_Bed):
    """A `_Bed` whose every listener command reaches the host only after its session opened."""

    async def exec_side(self, cmd: str, *a: Any, **kw: Any) -> CommandResult:
        if " -l -p " in cmd:
            await _opened_later().wait()
        return await super().exec_side(cmd, *a, **kw)

    async def spawn(self, cmd: str, **kw: Any) -> "asyncio.Task[CommandResult]":
        """What the host's `_exec_spawned` does: the task, once the command is typed."""

        async def opened() -> None:
            await _opened_later().wait()

        return await spawn_once_typed(lambda: _Bed.exec_side(self, cmd, **kw), opened)


async def _put(
    tmp_path: Path, bed: _SlowOpenBed, *, spawn: bool, made: list[Any] | None = None
) -> Any:
    src = tmp_path / "payload.bin"
    src.write_bytes(b"x" * 5)

    async def fake_connect(host: str, port: int, timeout: float = 2.0):
        bed.serve(port)
        return None, _FakeWriter()

    ft = _make_ft(AsyncMock(side_effect=bed.exec_side))
    if spawn:
        ft._spawn_cmd = bed.spawn
    if made is not None:
        made.append(ft)
    with (
        _fixed_scan_start(9000),
        patch.object(transfer_mod, "_NC_LISTENER_READY_TIMEOUT", _READY_TIMEOUT),
        patch.object(transfer_mod, "_connect_with_retry", new=fake_connect),
        patch.object(NcFileTransfer, "_verify_nc_dest_size", new=AsyncMock(return_value=None)),
        patch.object(NcFileTransfer, "_reap_nc_listener", new=AsyncMock(return_value=None)),
    ):
        per_file = await asyncio.wait_for(ft._put_files_nc([src], tmp_path / "dst"), 5.0)
    assert not ft._reserved_ports
    return per_file[src]


async def _get(
    tmp_path: Path, bed: _SlowOpenBed, *, spawn: bool, made: list[Any] | None = None
) -> Any:
    src = Path("/remote/data.bin")
    dst_dir = tmp_path / "dst"
    dst_dir.mkdir()

    class _Reader:
        async def read(self, _n: int) -> bytes:
            return b"hello"

    async def forward_port(*, dest_port: int) -> int:
        bed.serve(dest_port)
        return 15000

    ft = _make_ft(AsyncMock(side_effect=bed.exec_side), has_tunnel=True)
    ft._connections.forward_port = AsyncMock(side_effect=forward_port)
    if spawn:
        ft._spawn_cmd = bed.spawn
    if made is not None:
        made.append(ft)
    with (
        _fixed_scan_start(9000),
        patch.object(transfer_mod, "_NC_LISTENER_READY_TIMEOUT", _READY_TIMEOUT),
        patch.object(
            transfer_mod, "_connect_with_retry", AsyncMock(return_value=(_Reader(), _FakeWriter()))
        ),
        patch.object(NcFileTransfer, "_reap_nc_listener", new=AsyncMock(return_value=None)),
    ):
        per_file = await asyncio.wait_for(ft._get_files_nc_tunneled([src], dst_dir), 5.0)
    assert not ft._reserved_ports
    return per_file[src]


_DIRECTIONS = pytest.mark.parametrize("transfer", [_put, _get], ids=["put", "tunnelled-get"])


@pytest.mark.asyncio
@_DIRECTIONS
async def test_a_slow_session_open_is_not_counted_in_the_readiness_timeout(
    tmp_path: Path, transfer: Any
) -> None:
    bed = _SlowOpenBed()
    result = await transfer(tmp_path, bed, spawn=True)
    assert result.status is Status.Success, result.msg
    assert len(bed.listen_cmds) == 1, "the first listener was ready: no retry"


@pytest.mark.asyncio
@_DIRECTIONS
async def test_without_a_spawn_entry_the_open_is_counted(tmp_path: Path, transfer: Any) -> None:
    """The control: the same slow open through the fallback times out."""
    result = await transfer(tmp_path, _SlowOpenBed(), spawn=False)
    assert result.status is Status.Error
    assert "not ready within" in (result.msg or "")


@pytest.mark.asyncio
@_DIRECTIONS
async def test_a_cancel_while_the_spawn_is_pending_propagates_and_frees_the_port(
    tmp_path: Path, transfer: Any
) -> None:
    bed = _SlowOpenBed()
    entered = asyncio.Event()
    cancelled: list[str] = []

    async def spawn(cmd: str, **kw: Any) -> "asyncio.Task[CommandResult]":
        entered.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.append(re.search(r"-p (\d+)", cmd).group(1))  # type: ignore[union-attr]
            raise
        raise AssertionError("unreachable")

    bed.spawn = spawn  # type: ignore[method-assign]
    made: list[Any] = []
    running = asyncio.create_task(transfer(tmp_path, bed, spawn=True, made=made))
    await entered.wait()
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running
    assert cancelled == ["9000"]
    assert not made[0]._reserved_ports, "the reserved port is released"


@pytest.mark.asyncio
async def test_the_hosts_spawn_says_when_the_command_was_typed(piped: Any) -> None:
    host, conn = piped
    typed: list[int] = []
    real = conn.create_process

    async def refused(*_a: Any, **_kw: Any) -> Any:
        raise OSError("the session could not be opened")

    # First with no session open yet, so the refused open is the one this call needs.
    conn.create_process = refused
    task = await host._exec_spawned("echo never", timeout=30.0, on_typed=lambda: typed.append(0))
    await asyncio.wait({task})
    assert isinstance(task.exception(), OSError), "the open failed"
    assert typed == [], "nothing was typed"

    conn.create_process = real
    task = await host._exec_spawned(
        "echo typed", timeout=30.0, on_typed=lambda: typed.append(len(conn.processes))
    )
    assert (await task).status is Status.Success
    assert typed == [1], "once, with the command's session open"


class _ExecOverridden(UnixHost):
    """A host whose project overrides ``exec``, so the listener goes through ``exec_cmd``."""

    seen_logs: list[LogMode]

    async def exec(self, cmd: Any, **kw: Any) -> CommandResult:  # type: ignore[override]
        self.seen_logs.append(kw.get("log", LogMode.NORMAL))
        return CommandResult(command=str(cmd), output="", status=Status.Success, retcode=0)


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["spawn", "exec"])
async def test_a_listener_spawned_unlogged_reaches_the_hosts_exec_unlogged(route: str) -> None:
    from tests.unit.host.test_terminal_switch import _unix

    seen: list[LogMode] = []
    if route == "spawn":
        host = _unix(transfer="nc")

        async def in_turn(cmd: Any, **kw: Any) -> CommandResult:
            seen.append(kw["log"])
            kw["on_typed"]()
            return CommandResult(command=str(cmd), output="", status=Status.Success, retcode=0)

        patcher: Any = patch.object(host, "_exec_in_turn", new=in_turn)
    else:
        host = _ExecOverridden(
            ip="10.0.0.1",
            element=Element(name="box"),
            creds=[Cred(login="user", password="pass")],
            transfer="nc",
            log=LogMode.QUIET,
        )
        host.seen_logs = seen
        patcher = contextlib.nullcontext()
    try:
        ft = host._file_transfer
        assert isinstance(ft, NcFileTransfer)
        assert (ft._spawn_cmd is not None) is (route == "spawn")
        with patcher:
            task = await ft._spawn_listener("nc -l -p 4000 < /dev/null", log=LogMode.QUIET)
            await task
        assert seen == [LogMode.QUIET]
    finally:
        await host.close()
