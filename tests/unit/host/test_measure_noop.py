"""A session asks whether its telnet server throws ``IAC NOP`` away.

A real shell on a real terminal stands behind a model of each kind of telnet
server. otto's own command reads one line and says whether it is the word; the
two bytes go into the middle of that word. Nothing here measures time: every
result is an answer of the shell, and a limit only turns a hang into an error.
"""

import asyncio
import contextlib
import os
import tempfile
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

import pytest

from otto.cancel_safe import _cancel_and_join
from otto.host.command_frame import BashFrame, RawFrame, ZephyrFrame
from otto.host.console import ConsoleClient
from otto.host.session import NoopAnswer, TelnetSession
from otto.utils import wait_for_async
from tests._fixtures.controlling_pty import spawn_on_controlling_pty
from tests._fixtures.interactive_shell import SHELL_ARGV, SHELLS, shell_env
from tests.unit.host.test_telnet_noop import (
    _BACKSTOP,
    _KINDS,
    _client,
    _Parser,
    registry,  # noqa: F401 — autouse: nothing of these tests reaches the process's registry
)

pytestmark = pytest.mark.asyncio

_PLAIN = b"ottonoop\r"
_LITERAL = b"otto\xff\xff\xf1noop\r"
_COMMAND = b"otto\xff\xf1noop\r"
_ANSWERS = [_PLAIN, _LITERAL, _COMMAND]


# ---------------------------------------------------------------------------
# What a telnet server makes of its input, kind by kind
# ---------------------------------------------------------------------------


class _Qemu:
    """QEMU's ``-serial telnet:``: it takes three bytes for every command, also for one of two."""

    def __init__(self) -> None:
        self._command = b""

    def feed(self, data: bytes) -> bytes:
        device = bytearray()
        for byte in data:
            if not self._command and byte != 0xFF:
                device.append(byte)
                continue
            self._command += bytes([byte])
            if self._command == b"\xff\xff":
                device.append(0xFF)
            elif len(self._command) < 3:
                continue
            self._command = b""
        return bytes(device)


class _AtThePacketsStart:
    """Old Zephyr: a command is one only at the start of what a read returned."""

    def feed(self, data: bytes) -> bytes:
        while data[:1] == b"\xff" and data[:2] != b"\xff\xff":
            data = data[3 if data[1] >= 0xFB else 2 :]
        return data.replace(b"\xff\xff", b"\xff")


class _RawPort:
    """No telnet at all: the device gets every byte."""

    def feed(self, data: bytes) -> bytes:
        return data


class _SevenBits(_Parser):
    """A raw port to a line of seven bits, where the open's own negotiation is left out."""

    def feed(self, data: bytes) -> bytes:
        return bytes(byte & 0x7F for byte in data) if data in _ANSWERS else super().feed(data)


class _HidesBoth(_Parser):
    """It keeps the two bytes from the device also where they are data."""

    def feed(self, data: bytes) -> bytes:
        return super().feed(data).replace(b"\xff\xf1", b"")


async def _write_all(fd: int, data: bytes) -> None:
    """Write *data* to the non-blocking *fd*, each time once it has room."""
    loop = asyncio.get_running_loop()
    while data:
        room = asyncio.Event()
        loop.add_writer(fd, room.set)
        try:
            await room.wait()
        finally:
            loop.remove_writer(fd)
        with contextlib.suppress(BlockingIOError):
            data = data[os.write(fd, data) :]


class _Telnetd:
    """A server of one *kind* with a shell on a terminal behind it.

    *swallows* never reaches the shell: ``swallowed`` is set instead, and the
    shell goes on waiting for its line.
    """

    def __init__(self, kind: Callable[[], Any], argv: list[str], env: dict[str, str]) -> None:
        self._kind, self._argv, self._env = kind, argv, env
        self._writers: list[asyncio.StreamWriter] = []
        self._serving: list[asyncio.Task[Any]] = []
        self.ptys: list[Any] = []
        self.got = bytearray()
        self.swallows: bytes | None = None
        self.hangs_up_on: bytes | None = None
        self.swallowed = asyncio.Event()

    async def start(self) -> int:
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        return self._server.sockets[0].getsockname()[1]

    async def close(self) -> None:
        self._server.close()
        for writer in self._writers:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()
        await _cancel_and_join(self._serving)
        for pty in self.ptys:
            asyncio.get_running_loop().remove_reader(pty.controller)
            pty.close()

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._writers.append(writer)
        self._serving.append(cast("asyncio.Task[Any]", asyncio.current_task()))
        pty = spawn_on_controlling_pty(self._argv, env=self._env)
        self.ptys.append(pty)
        os.set_blocking(pty.controller, False)  # a stalled shell must not stall the loop
        loop, server = asyncio.get_running_loop(), self._kind()

        def readable() -> None:
            try:
                writer.write(os.read(pty.controller, 4096))
            except BlockingIOError:
                return
            except OSError:
                loop.remove_reader(pty.controller)

        loop.add_reader(pty.controller, readable)
        with contextlib.suppress(OSError):
            while data := await reader.read(4096):
                self.got += data
                if self.hangs_up_on is not None and self.hangs_up_on in data:
                    writer.close()
                    return
                if self.swallows is not None and self.swallows in data:
                    self.swallowed.set()
                    continue
                await _write_all(pty.controller, server.feed(data))


@asynccontextmanager
async def _line(
    kind: Callable[[], Any] = _Parser,
    *,
    term: str = "telnet",
    shell: str = "bash",
    history: bool = False,
    overlay: dict[str, str] | None = None,
    **pacing: Any,
) -> AsyncIterator[tuple[TelnetSession, _Telnetd, Path]]:
    """A session on *shell* behind a server of *kind*, opened and answering."""
    with (
        tempfile.TemporaryDirectory(prefix="otto-mnoop-") as home,
        tempfile.TemporaryDirectory(prefix="otto-mnoop-fakes-") as fakes,
    ):
        more = {"LC_ALL": "C.UTF-8", **{k: v.format(home=home) for k, v in (overlay or {}).items()}}
        telnetd = _Telnetd(kind, SHELL_ARGV[shell], shell_env(shell, home, fakes, overlay=more))
        client = _client(term, await telnetd.start(), accepts=False)
        await client.connect()
        which = "console_client" if isinstance(client, ConsoleClient) else "client"
        session = TelnetSession(
            client.reader,
            client.writer,
            shell_history=history,
            **{which: client},
            **pacing,
        )
        try:
            assert await _says_fine(session)
            telnetd.got.clear()
            yield session, telnetd, Path(home)
        finally:
            await session.close()
            await telnetd.close()


async def _says_fine(session: TelnetSession) -> bool:
    done = await session.run_cmd(cmd="echo fine", timeout=_BACKSTOP)
    return (done.retcode, done.output) == (0, "fine")


@contextlib.contextmanager
def _writes(session: TelnetSession) -> "contextlib._GeneratorContextManager[list[bytes]] | Any":
    """Every write the connection got, in order, before the network joins or cuts any."""
    transport, seen = session._writer.transport, []
    send = transport.write

    def sent(data: bytes) -> None:
        seen.append(bytes(data))
        send(data)

    with patch.object(transport, "write", sent):
        yield seen


# ---------------------------------------------------------------------------
# What is answered
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kind", "taken"),
    [
        (_Parser, True),
        (_Qemu, False),
        (_AtThePacketsStart, False),
        (_RawPort, False),
        (_SevenBits, False),
        (_HidesBoth, None),
    ],
    ids=["discards", "qemu", "packet-start", "raw-port", "seven-bits", "hides-both"],
)
async def test_each_kind_of_server(kind: Callable[[], Any], taken: bool | None):
    async with _line(kind) as (session, _, _home):
        got = await session._measure_noop(timeout=_BACKSTOP)
        assert got.intact is taken
        assert bool(got.reason) is (taken is None)
        assert await _says_fine(session)


@pytest.mark.parametrize(
    ("kind", "typed"),
    [(lambda: _Always(b"ottoXnoop\r"), 1), (_HidesBoth, 2)],
    ids=["after-round-one", "after-round-two"],
)
async def test_it_stops_at_the_first_answer_that_settles_it(kind: Callable[[], Any], typed: int):
    """A word that is changed, or two bytes that stay unseen: the rest would prove nothing."""
    async with _line(kind) as (session, telnetd, _home):
        got = await session._measure_noop(timeout=_BACKSTOP)
        assert got.intact is None
        assert await _says_fine(session)
        for count, answer in enumerate(_ANSWERS):
            assert (answer in telnetd.got) is (count < typed), answer


class _Always(_Parser):
    """Whatever word is typed, the shell gets *instead*."""

    def __init__(self, instead: bytes) -> None:
        super().__init__()
        self._instead = instead

    def feed(self, data: bytes) -> bytes:
        return self._instead if data in _ANSWERS else super().feed(data)


@pytest.mark.parametrize("term", _KINDS)
async def test_the_two_bytes_are_never_cut(term: str):
    """The host cuts what it writes, here between the two; each answer is one write all the same."""
    size = _COMMAND.index(b"\xff") + 1
    assert _COMMAND[size:].startswith(b"\xf1")
    async with _line(term=term, write_chunk_size=size) as (session, telnetd, _home):
        with _writes(session) as seen:
            got = await session._measure_noop(timeout=_BACKSTOP)
        assert got == NoopAnswer(intact=True)
        assert [data for data in seen if data in _ANSWERS] == _ANSWERS
        rest = [data for data in seen if data not in _ANSWERS]
        assert rest
        assert all(len(data) <= size and b"\xff" not in data for data in rest)
        assert b"".join(seen) == bytes(telnetd.got)


_EDITING = {"emacs": "set -o emacs", "vi": "set -o vi"}


@pytest.mark.parametrize("editing", _EDITING)
@pytest.mark.parametrize(
    ("kind", "taken"), [(_Parser, True), (_RawPort, False)], ids=["discards", "raw-port"]
)
@pytest.mark.parametrize("shell", [name for name, _ in SHELLS])
async def test_every_shell_notices_the_bytes(
    shell: str, kind: Callable[[], Any], taken: bool, editing: str
):
    """``read`` takes the line from the terminal, so the shell's own line editing is no matter."""
    async with _line(kind, shell=shell) as (session, _, _home):
        await session.run_cmd(cmd=f"{_EDITING[editing]} 2>/dev/null", timeout=_BACKSTOP)
        assert await session._measure_noop(timeout=_BACKSTOP) == NoopAnswer(intact=taken)
        assert await _says_fine(session)


_RECORDS_A_LINE = ("bash", "ksh", "mksh")
"""Shells that kept otto's line in their history file when ``shell_history`` asks for one.

The others keep none here, so for them the test only shows that they do not.
"""


@pytest.mark.parametrize("history", [False, True], ids=["quiet", "shell_history"])
@pytest.mark.parametrize("shell", [name for name, _ in SHELLS])
async def test_the_bytes_never_reach_the_history(shell: str, history: bool):
    """The command may be recorded, where the user wants a history. What ``read`` took never is."""
    keeps = {"HISTFILE": "{home}/history", "HISTSIZE": "500", "SAVEHIST": "500"}
    async with _line(_RawPort, shell=shell, history=history, overlay=keeps) as (session, far, home):
        got = await session._measure_noop(timeout=_BACKSTOP)
        assert got == NoopAnswer(intact=False)
        await session.write_transport(data="exit\n")
        await wait_for_async(
            lambda: far.ptys[0].proc.poll() is not None,
            timeout=_BACKSTOP,
            interval=0.005,
            on_timeout="the shell did not leave",
        )
        kept = b"".join(file.read_bytes() for file in home.rglob("*") if file.is_file())
    assert b"otto\xff" not in kept
    assert b"otto\xf1" not in kept
    if shell in _RECORDS_A_LINE:
        assert (b"IFS= read -r" in kept) is history


async def test_it_leaves_no_variable_behind():
    """The line runs in otto's own subshell: a ``w`` of the user's keeps its value."""
    async with _line() as (session, _, _home):
        await session.run_cmd(cmd="w=mine", timeout=_BACKSTOP)
        assert await session._measure_noop(timeout=_BACKSTOP) == NoopAnswer(intact=True)
        assert (await session.run_cmd(cmd="echo $w", timeout=_BACKSTOP)).output == "mine"


# ---------------------------------------------------------------------------
# Where nothing is asked
# ---------------------------------------------------------------------------


def _raw_landing(session: TelnetSession) -> None:
    session._frame = RawFrame()


def _zephyr(session: TelnetSession) -> None:
    session._frame = ZephyrFrame()


def _frame_without_the_command(session: TelnetSession) -> None:
    class Custom(BashFrame):
        def compare_line(self, *, want: str, ready: str) -> str | None:
            return None

    session._frame = Custom()


def _in_an_application(session: TelnetSession) -> None:
    session._app_shell = object()  # type: ignore[assignment]


def _after_an_unfinished_stop(session: TelnetSession) -> None:
    session._needs_recovery = True


def _writer_without_send_iac(session: TelnetSession) -> None:
    class Writer:
        """Somebody else's: it has what a session needs, and no raw write."""

        def __init__(self, writer: Any) -> None:
            self.transport, self.write, self.close = writer.transport, writer.write, writer.close

    session._writer = Writer(session._writer)


@pytest.mark.parametrize(
    "but",
    [
        _raw_landing,
        _zephyr,
        _frame_without_the_command,
        _in_an_application,
        _after_an_unfinished_stop,
        _writer_without_send_iac,
    ],
)
async def test_nothing_is_typed_where_it_cannot_be_measured(but: Callable[[TelnetSession], None]):
    async with _line() as (session, _, _home):
        was = {name: getattr(session, name) for name in ("_frame", "_app_shell", "_writer")}
        but(session)
        try:
            with _writes(session) as seen:
                got = await session._measure_noop(timeout=_BACKSTOP)
        finally:
            vars(session).update(was, _needs_recovery=False)
        assert got.intact is None
        assert got.reason
        assert seen == []
        assert await _says_fine(session)


# ---------------------------------------------------------------------------
# What is no answer
# ---------------------------------------------------------------------------


class _OnTheCommand(_Parser):
    """The device gets *instead* where the third round's answer comes in."""

    def __init__(self, instead: bytes) -> None:
        super().__init__()
        self._instead = instead

    def feed(self, data: bytes) -> bytes:
        return self._instead if data == _COMMAND else super().feed(data)


async def test_a_read_that_fails_is_no_answer():
    """An end of file is no changed word."""
    async with _line(lambda: _OnTheCommand(b"\x04")) as (session, far, _home):
        got = await session._measure_noop(timeout=_BACKSTOP)
        assert got.intact is None
        assert got.reason
        assert _COMMAND in far.got
        assert await _says_fine(session)


@pytest.mark.parametrize("word", ["same", "other"])
async def test_a_word_of_a_command_that_did_not_end_is_no_answer(word: str):
    """The word came, and then the limit: nobody knows what else would have."""
    kind = _Parser if word == "same" else _RawPort
    async with _line(kind) as (session, _far, _home):
        run_cmd, calls = session.run_cmd, []

        async def run(**kwargs: Any) -> Any:
            calls.append(kwargs)
            if len(calls) == 3:
                kwargs.update(cmd=f"{kwargs['cmd']}; sleep 600", timeout=0.5)
            return await run_cmd(**kwargs)

        with patch.object(session, "run_cmd", run):
            got = await session._measure_noop(timeout=_BACKSTOP)
        assert got.intact is None
        assert "timed out" in got.reason
        assert await _says_fine(session)


@pytest.mark.parametrize(
    ("before", "between", "after"),
    [
        ("set -x; ", "", ""),
        ("echo otto_reads; ", "", ""),
        ("echo more; ", "", ""),
        ("", " echo ottoXnoop;", ""),
        ("", "", "; (exit 3)"),
    ],
    ids=["traced", "ready-twice", "more-before", "more-between", "fails-at-the-end"],
)
async def test_output_that_is_not_the_two_lines_is_no_answer(before, between, after):
    """The answer is typed once: a second one would be read as a command."""

    class SaysMore(BashFrame):
        def compare_line(self, *, want: str, ready: str) -> str | None:
            asked = super().compare_line(want=want, ready=ready)
            assert asked is not None
            says, reads = asked.split(";", 1)
            return f"{before}{says};{between}{reads}{after}"

    async with _line() as (session, far, _home):
        session._frame = SaysMore()
        got = await session._measure_noop(timeout=_BACKSTOP)
        assert got.intact is None
        assert got.reason
        assert bytes(far.got).count(_PLAIN) == 1
        assert _LITERAL not in far.got
        assert await _says_fine(session)


# ---------------------------------------------------------------------------
# One turn
# ---------------------------------------------------------------------------


async def _released(far: _Telnetd, held: bytes, other: "asyncio.Task[Any]") -> None:
    """Give the shell what the far end *held*, once *other* had every chance to type."""
    await asyncio.wait_for(far.swallowed.wait(), _BACKSTOP)
    for _ in range(50):
        await asyncio.sleep(0)
    assert not other.done()
    far.swallows = None
    os.write(far.ptys[0].controller, far._kind().feed(held))


@pytest.mark.parametrize("held", _ANSWERS, ids=["round-one", "round-two", "round-three"])
async def test_no_other_command_comes_between_the_rounds(held: bytes):
    async with _line() as (session, far, _home):
        far.swallows = held
        asking = asyncio.create_task(session._measure_noop(timeout=_BACKSTOP))
        await asyncio.wait_for(far.swallowed.wait(), _BACKSTOP)
        beside = asyncio.create_task(session.run_cmd(cmd="echo beside", timeout=_BACKSTOP))
        await _released(far, held, beside)
        assert await asking == NoopAnswer(intact=True)
        assert (await beside).output == "beside"
        wire = bytes(far.got)
        assert wire.index(_COMMAND) < wire.index(b"beside")


async def test_two_commands_of_one_session_take_turns():
    """The second waits for the first one's end, and types nothing into what that one reads."""
    async with _line() as (session, far, _home):
        far.swallows = b"mine\r"
        first = asyncio.create_task(
            session.run_cmd(
                cmd="echo go; read -r line; echo got $line",
                expects=[("go", "mine\n")],
                timeout=_BACKSTOP,
            )
        )
        await asyncio.wait_for(far.swallowed.wait(), _BACKSTOP)
        second = asyncio.create_task(session.run_cmd(cmd="echo second", timeout=_BACKSTOP))
        await _released(far, b"mine\r", second)
        assert (await first).output.splitlines() == ["go", "got mine"]
        assert (await second).output == "second"


# ---------------------------------------------------------------------------
# What it leaves behind
# ---------------------------------------------------------------------------


def _shorten_the_third(session: TelnetSession, far: _Telnetd) -> Any:
    """The third command's limit ends at once; the two before it keep theirs."""
    run_cmd, calls = session.run_cmd, []

    async def run(**kwargs: Any) -> Any:
        calls.append(kwargs)
        if len(calls) == 3:
            kwargs["timeout"] = 0.2
        return await run_cmd(**kwargs)

    return patch.object(session, "run_cmd", run)


async def test_a_line_that_is_never_answered_ends_as_not_measured():
    """The stop is written the ordinary way, and the session works afterwards."""
    async with _line() as (session, far, _home):
        far.swallows = _COMMAND
        with _shorten_the_third(session, far), _writes(session) as seen:
            got = await session._measure_noop(timeout=_BACKSTOP)
        assert got.intact is None
        assert "timed out" in got.reason
        assert b"\x03" in b"".join(seen[seen.index(_COMMAND) + 1 :])
        assert [data for data in seen if b"\xff" in data] == [_LITERAL, _COMMAND]
        assert await _says_fine(session)


async def test_a_line_that_is_dropped_ends_as_not_measured():
    async with _line() as (session, far, _home):
        far.hangs_up_on = _COMMAND
        got = await session._measure_noop(timeout=_BACKSTOP)
        assert got.intact is None
        assert got.reason


@pytest.mark.parametrize("held", _ANSWERS, ids=["round-one", "round-two", "round-three"])
@pytest.mark.parametrize("then", ["goes-on", "closes"])
async def test_a_cancel_leaves_a_working_session(then: str, held: bytes):
    async with _line(_RawPort) as (session, far, _home):
        far.swallows = held
        asking = asyncio.create_task(session._measure_noop(timeout=_BACKSTOP))
        await asyncio.wait_for(far.swallowed.wait(), _BACKSTOP)
        asking.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asking
        if then == "closes":
            await asyncio.wait_for(session.close(), _BACKSTOP)
            assert not session.alive
            return
        far.swallows = None
        # A user who types the word gets it as it is: only the measurement's answer is replaced.
        typed = await session.run_cmd(
            cmd="echo go; read -r line; echo ${#line}",
            expects=[("go", "ottonoop\n")],
            timeout=_BACKSTOP,
        )
        assert typed.output.splitlines() == ["go", "8"]
