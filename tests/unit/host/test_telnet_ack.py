"""A telnet client acknowledges what it read at once.

A telnet server can send an answer in several small segments, and its kernel
holds each one until the one before it is acknowledged. A client kernel that
delays its acknowledgement (Linux: about 40 ms) then delays every command. The
tests ask the kernel which of the two it does, so nothing here measures time.
"""

import asyncio
import errno
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest

from otto.host.telnet import _OpenRecord, _owned_factory, open_telnet_connection

pytestmark = pytest.mark.asyncio

_BACKSTOP = 30.0
"""Seconds until a wait that lost its event is an error; no result depends on it."""

_EXCHANGES = 5
"""More than one: a fresh connection acknowledges its first segments at once by itself."""


def _acknowledges_at_once(writer: Any) -> bool:
    """Whether the kernel is out of its delayed-acknowledgement mode on *writer*'s connection."""
    sock = writer.transport.get_extra_info("socket")
    return bool(sock.getsockopt(socket.IPPROTO_TCP, socket.TCP_QUICKACK))


@asynccontextmanager
async def _connected(**options: Any) -> AsyncIterator[tuple[Any, Any]]:
    """A stream to a server that answers ``cmd`` with part 1, and sends part 2 when asked."""

    released = asyncio.Event()

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while line := await reader.readline():
                if line.endswith(b"cmd\n"):
                    writer.write(b"part1\n")
                elif line.endswith(b"more\n"):
                    writer.write(b"part2\n")
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            finally:
                released.set()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    try:
        reader, writer = await open_telnet_connection(
            "127.0.0.1",
            port=server.sockets[0].getsockname()[1],
            encoding=False,
            connect_minwait=0,
            connect_maxwait=0.1,
            **options,
        )
        try:
            yield reader, writer
        finally:
            writer.close()
            await asyncio.wait_for(released.wait(), _BACKSTOP)
    finally:
        server.close()
        await asyncio.wait_for(server.wait_closed(), _BACKSTOP)


async def _exchange(reader: Any, writer: Any) -> bool:
    """One command in two parts; whether part 1 was acknowledged at once.

    Asked between the parts: once the server has sent both by itself, the
    kernel's answer says nothing about the wait.
    """
    writer.write(b"cmd\n")
    await asyncio.wait_for(reader.readuntil(b"part1\n"), _BACKSTOP)
    at_once = _acknowledges_at_once(writer)
    writer.write(b"more\n")
    await asyncio.wait_for(reader.readuntil(b"part2\n"), _BACKSTOP)
    return at_once


@pytest.mark.parametrize("forwarded", [False, True], ids=["direct", "forwarded"])
@pytest.mark.parametrize("watched", [False, True], ids=["plain", "with-on-answer"])
async def test_every_read_asks_before_it_is_handed_on(watched: bool, forwarded: bool):
    """The kernel forgets the request, so it is made again for each read.

    With *on_answer*, which wraps the first read only and then puts back the
    method it found, later reads must still ask. A connection through a
    forward asks like any other.
    """
    seen: list[Any] = []

    class _Receiver(asyncio.Protocol):
        def data_received(self, data: bytes) -> None:
            seen.append(data)

    class _Socket:
        def setsockopt(self, *option: int) -> None:
            seen.append(option)

    class _Transport(asyncio.Transport):
        def get_extra_info(self, name: str, default: Any = None) -> Any:
            return _Socket() if name == "socket" else default

    record = _OpenRecord()
    protocol = _owned_factory(
        _Receiver,
        single_client=False,
        record=record,
        on_answer=(lambda: None) if watched else None,
        forwarded=forwarded,
    )()
    protocol.connection_made(_Transport())
    # What the opener does once the stream is the caller's.
    record.protocol = record.transport = record.sock = None
    for data in (b"one", b"two", b"three"):
        protocol.data_received(data)
    ask = (socket.IPPROTO_TCP, socket.TCP_QUICKACK, 1)
    assert seen == [ask, b"one", ask, b"two", ask, b"three"]


@pytest.mark.parametrize("watched", [False, True], ids=["plain", "with-on-answer"])
async def test_the_kernel_stops_delaying_its_acknowledgements(watched: bool):
    """The same on a real connection, as the kernel tells it."""
    answered: list[bool] = []
    options = {"on_answer": lambda: answered.append(True)} if watched else {}
    async with _connected(**options) as (reader, writer):
        at_once = [await _exchange(reader, writer) for _ in range(_EXCHANGES)]
    assert at_once == [True] * _EXCHANGES
    assert answered == [True] * watched


async def test_a_platform_without_the_option_still_reads(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delattr(socket, "TCP_QUICKACK", raising=False)
    async with _connected() as (reader, writer):
        writer.write(b"cmd\n")
        assert await asyncio.wait_for(reader.readuntil(b"part1\n"), _BACKSTOP) == b"part1\n"


async def test_a_socket_that_refuses_the_option_still_reads():
    """A Unix socket has no TCP options and says so with an error."""
    received: asyncio.Future[bytes] = asyncio.get_running_loop().create_future()

    class _Receiver(asyncio.Protocol):
        def data_received(self, data: bytes) -> None:
            received.set_result(data)

        def connection_lost(self, exc: Exception | None) -> None:
            if not received.done():
                received.set_exception(exc or ConnectionError("closed before anything was read"))

    near, far = socket.socketpair(socket.AF_UNIX)
    with near, far:
        with pytest.raises(OSError, match=rf"Errno {errno.EOPNOTSUPP}\b"):
            near.setsockopt(socket.IPPROTO_TCP, socket.TCP_QUICKACK, 1)
        near.setblocking(False)
        factory = _owned_factory(_Receiver, single_client=False, record=_OpenRecord())
        transport, _ = await asyncio.get_running_loop().create_connection(factory, sock=near)
        try:
            far.sendall(b"hello")
            assert await asyncio.wait_for(received, _BACKSTOP) == b"hello"
        finally:
            transport.close()
