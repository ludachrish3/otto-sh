"""A console whose far end dies fails its next command clearly, within its bound (#1905).

The shape on the bed: a second client connects to a Zephyr 2.7 console that
serves one, the guest crashes refusing it (#1850), and the default session's
next command is typed into a console that no longer answers. Behind a hop the
guest's death sends otto nothing (no FIN, no RST), so a silent console is
indistinguishable from a slow command until the command's own deadline: the
command times out, otto interrupts it, nothing answers the interrupt either,
and the session is dead. That verdict must reach the caller in the result,
not only the debug log, and inside the command's bound plus the stop's.

A console whose far end closes the connection is the other half: its next
command fails at once, on the EOF.

These drive a real ``ZephyrHost`` against a loopback peer that behaves like the
guest: it answers otto's frame until it "crashes", then reads and discards
everything (silent) or aborts the connection (dead).
"""

import asyncio
import contextlib
import re
from typing import Any

import pytest
from typing_extensions import Self  # `typing.Self` is 3.11+; otto's floor is 3.10

from otto.host import ZephyrHost
from otto.host.element import Element
from otto.host.options import TelnetOptions
from otto.logger.mode import LogMode
from otto.utils import Status

_TOKEN = re.compile(r"__OTTO_\w+?__")

_COMMAND_TIMEOUT = 1.0
"""The bound the commands under test run with: short, so a hang shows as one."""

_SLACK = 2.0
"""What the loop may add to a bound on a loaded runner before a test calls it a hang."""


class _CrashingZephyrPeer:
    """A loopback Zephyr-like shell that crashes when a second client connects.

    Until it crashes it answers otto's frame: a marker token is rejected, as
    the shell rejects an unknown command, ``retval`` prints 0, and any other
    line is echoed back as its output. A second client while one is attached
    gets neither a refusal nor an answer (2.7's refusal frees the connection
    without closing it), and the guest is then dead: *after* decides what
    every client sees from then on, ``"silent"`` (bytes are read and dropped,
    the connection stays open: a crashed guest behind a hop) or ``"dead"``
    (the connection is aborted at the first line).
    """

    def __init__(self, *, after: str) -> None:
        self.after = after
        self.crashed = False
        self.port = 0
        self.attached = 0
        self._server: asyncio.Server | None = None
        self._tasks: set[asyncio.Task[Any]] = set()

    async def __aenter__(self) -> Self:
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *exc: object) -> None:
        assert self._server is not None
        self._server.close()
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        await self._server.wait_closed()

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        assert task is not None
        self._tasks.add(task)
        if self.attached:
            self.crashed = True
        self.attached += 1
        pending = ""
        try:
            while data := await reader.read(4096):
                pending += data.decode("latin-1")
                *complete, pending = re.split(r"[\r\n]", pending)
                for line in complete:
                    if self.crashed and self.after == "dead":
                        writer.transport.abort()
                        return
                    if self.crashed:
                        continue
                    if token := _TOKEN.search(line):
                        writer.write(f"\r\n{token.group()}: command not found\r\nuart:~$ ".encode())
                    elif line.endswith("retval"):
                        writer.write(b"\r\n0\r\nuart:~$ ")
                    elif line.strip():
                        writer.write(f"\r\n{line.strip()}\r\nuart:~$ ".encode())
                    await writer.drain()
        except ConnectionError:
            pass
        finally:
            self.attached -= 1
            writer.close()
            with contextlib.suppress(ConnectionError):
                await writer.wait_closed()


def _zephyr(port: int) -> ZephyrHost:
    """A Zephyr host on a loopback peer; the family forces single-client and no login."""
    return ZephyrHost(
        ip="127.0.0.1",
        element=Element(name="zephyr27_fat"),
        log=LogMode.QUIET,
        telnet_options=TelnetOptions(
            port=port,
            echo_negotiation_timeout=0.05,
            extra={"connect_minwait": 0, "connect_maxwait": 0.05},
        ),
    )


async def _crash_with_a_second_open(host: ZephyrHost) -> None:
    """Run one command, then crash the guest with a second open that is given up on.

    The bed test's sequence (``test_default_session_survives_second_open_attempt``):
    the second open gets no answer, and the caller cancels it.
    """
    assert (await host.run("kernel version")).is_ok
    with pytest.raises((asyncio.TimeoutError, ConnectionError)):
        await asyncio.wait_for(host.open_session("aux"), timeout=0.5)


@pytest.mark.asyncio
async def test_a_silent_dead_console_fails_the_next_command_naming_it_within_its_bound():
    """The default session's command on a console that went silent says the shell is dead.

    Bounded by the command's timeout and the stop's bound, never by the
    caller's own (pytest's) timeout, and the result says the shell did not
    answer the interrupt rather than only that the command was slow.
    """
    async with _CrashingZephyrPeer(after="silent") as peer:
        host = _zephyr(peer.port)
        try:
            await _crash_with_a_second_open(host)
            session = host._live_session_mgr()._live_default_session()
            assert session is not None
            bound = _COMMAND_TIMEOUT + session._stop_bound() + _SLACK
            loop = asyncio.get_running_loop()
            started = loop.time()
            run = host.run("kernel uptime", timeout=_COMMAND_TIMEOUT)
            result = (await asyncio.wait_for(run, bound)).only
            elapsed = loop.time() - started
        finally:
            await host.close()

    assert result.status is Status.Error
    assert result.timed_out
    assert elapsed < bound
    assert result.msg.startswith(f"Command timed out after {_COMMAND_TIMEOUT}s; ")
    assert "the shell did not answer otto's interrupt" in result.msg, result.msg
    assert "its session is dead" in result.msg, result.msg


@pytest.mark.asyncio
async def test_a_named_session_on_a_silent_dead_console_is_refused_with_the_reason():
    """Once the stop found the shell dead, the session's next use is refused at once, saying why."""
    async with _CrashingZephyrPeer(after="silent") as peer:
        host = _zephyr(peer.port)
        try:
            session = await host.open_session("work")
            assert (await session.run("kernel version")).is_ok
            peer.crashed = True
            assert (await session.run("kernel uptime", timeout=_COMMAND_TIMEOUT)).only.timed_out
            with pytest.raises(RuntimeError, match="session is not alive") as refused:
                await asyncio.wait_for(session.run("kernel uptime"), _SLACK)
        finally:
            await host.close()

    assert "the shell did not answer otto's interrupt" in str(refused.value)


@pytest.mark.asyncio
async def test_a_console_whose_connection_dies_fails_the_next_command_at_once():
    """A console whose far end closes the connection fails the next command on the EOF, at once."""
    async with _CrashingZephyrPeer(after="dead") as peer:
        host = _zephyr(peer.port)
        try:
            await _crash_with_a_second_open(host)
            result = (await asyncio.wait_for(host.run("kernel uptime"), _SLACK)).only
        finally:
            await host.close()

    assert result.status is Status.Error
    assert not result.timed_out
    assert "Session died unexpectedly" in result.output
