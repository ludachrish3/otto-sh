"""The e2e raw console helper holds a line only once the line answers it (#2124).

A single-client console server (ser2net with ``max-connections: 1``) accepts
a second client's TCP connection and closes it at once. Before #2124 the raw
helper handed such a connection out as if it held the line, so
``test_busy_console_fails_loud`` acted on a line nobody held and otto's open
succeeded. Each test here serves a loopback "console" that refuses its
first connections the way ser2net does, and dials it with
:func:`tests.e2e.console._raw.raw_direct`, the path every raw helper shares.
"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import pytest

from tests.e2e.console import _raw

pytestmark = pytest.mark.asyncio


@asynccontextmanager
async def _console(refusals: int) -> AsyncIterator[tuple[int, list[str]]]:
    """A loopback console that closes its first *refusals* clients at once.

    Every later client gets ``login:`` for each CR it types. Yields the port
    and the log of what each connection met (``refused`` / ``held``).
    """
    met: list[str] = []

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if len(met) < refusals:
            met.append("refused")
            writer.close()
            return
        met.append("held")
        try:
            while data := await reader.read(256):
                if b"\r" in data:
                    writer.write(b"\r\ntest2 login: ")
                    await writer.drain()
        finally:
            writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    try:
        yield server.sockets[0].getsockname()[1], met
    finally:
        server.close()
        await server.wait_closed()


async def test_a_refused_connection_is_retried_until_the_line_answers(monkeypatch):
    monkeypatch.setattr(_raw, "_ANSWER_TIMEOUT", 2.0)
    async with _console(refusals=2) as (port, met), _raw.raw_direct("127.0.0.1", port) as line:
        assert _raw.ends_at_login(line.answer), line.answer
        assert met == ["refused", "refused", "held"]


async def test_a_line_that_never_answers_fails_at_the_holder_naming_it(monkeypatch):
    monkeypatch.setattr(_raw, "_ANSWER_TIMEOUT", 2.0)
    monkeypatch.setattr(_raw, "_HOLD_TIMEOUT", 3.0)
    async with _console(refusals=1_000) as (port, met):
        with pytest.raises(AssertionError, match=rf"never held the console at 127\.0\.0\.1:{port}"):
            async with _raw.raw_direct("127.0.0.1", port):
                pytest.fail("the holder handed out a connection the console refused")
    assert met, "the console met no connection"
    assert set(met) == {"refused"}, met
