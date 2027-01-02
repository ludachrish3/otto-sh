"""Output that arrives through a forward is answered with the telnet no-operation command.

A telnet server sends one answer in several small segments, and its kernel
holds each until the one before it is acknowledged. Through an ssh hop otto
cannot ask the hop's kernel to acknowledge at once, but bytes of its own carry
the acknowledgement along. ``IAC NOP`` (``ff f1``) is bytes that the telnet
server discards, where the server really does: ``accepts_iac_nop``.

Nothing here measures time. A far end that holds its next piece back until it
has read the two bytes shows that they come. That they do NOT come is read from
what stands before an ordinary write that follows, never from a wait.
"""

import asyncio
import contextlib
import functools
import os
import tempfile
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager
from typing import Any
from unittest.mock import AsyncMock, MagicMock, call, patch

import pytest
from asyncssh import SSHClientConnection
from pydantic import SecretStr
from typing_extensions import Self

from otto.host import console as console_mod
from otto.host import interact
from otto.host import telnet as telnet_mod
from otto.host.connections import ConnectionManager, ConsoleEndpoint
from otto.host.console import ConsoleClient
from otto.host.element import Element
from otto.host.login_proxy import Cred
from otto.host.options import ConsoleOptions, TelnetOptions
from otto.host.session import TelnetSession
from otto.host.telnet import TelnetClient, open_telnet_connection
from otto.host.unix_host import UnixHost
from otto.labs.loader import Lab
from otto.logger.mode import LogMode
from otto.utils import wait_for_async
from tests._fixtures.controlling_pty import spawn_on_controlling_pty
from tests.unit.host._sessions import session_manager

pytestmark = pytest.mark.asyncio

_BACKSTOP = 30.0
"""Seconds until a wait that lost its event is an error; no result depends on it."""

_NOP = b"\xff\xf1"
_BOUND = 64
"""How many pieces are answered between two writes, as the docs promise it."""
_KINDS = ["telnet", "console"]
_BridgeWriter = Callable[[bytes], Awaitable[None]]
_QUICK_OPEN: dict[str, Any] = {"connect_minwait": 0.0, "connect_maxwait": 0.1}


@pytest.fixture(autouse=True)
def registry(monkeypatch: pytest.MonkeyPatch) -> set[Any]:
    """A fresh emergency registry per test, so nothing reaches the process's real one."""
    fresh: set[Any] = set()
    monkeypatch.setattr(telnet_mod, "_live_console_transports", fresh)
    return fresh


async def _all_released() -> None:
    """Every one-client stream of the test was released, and seen to be."""
    await wait_for_async(
        lambda: not telnet_mod._live_console_transports,
        timeout=_BACKSTOP,
        interval=0.001,
        on_timeout="a stream of the test is still registered as held",
    )


class _Parser:
    """A telnet server's input: ``feed`` returns what the device behind it reads.

    Keeps its state between two feeds, so the cut between them does not matter.
    """

    def __init__(self) -> None:
        self._command = b""

    def feed(self, data: bytes) -> bytes:
        device = bytearray()
        for byte in data:
            if not self._command:
                if byte == 0xFF:
                    self._command = b"\xff"
                else:
                    device.append(byte)
                continue
            self._command += bytes([byte])
            if self._command == b"\xff\xff":
                device.append(0xFF)
            elif len(self._command) == 2 and byte >= 0xFA:
                continue  # an option follows, or a sub-negotiation
            elif self._command[1] == 0xFA and not self._command.endswith(b"\xff\xf0"):
                continue
            self._command = b""
        return bytes(device)


class _FarEnd:
    """A raw server on loopback that keeps every byte it got, the two of a NOP included.

    One connection after another: ``says`` goes to the last one.
    """

    def __init__(self) -> None:
        self.got = bytearray()
        self.port = 0
        self._news = asyncio.Event()
        self._writers: list[asyncio.StreamWriter] = []
        self._server: asyncio.Server | None = None

    async def __aenter__(self) -> Self:
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *exc: object) -> None:
        assert self._server is not None
        self._server.close()
        for writer in self._writers:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()
        await self._server.wait_closed()

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._writers.append(writer)
        self._news.set()
        with contextlib.suppress(ConnectionError):
            while data := await reader.read(4096):
                self.got += data
                self._news.set()

    async def _until(self, seen: Callable[[], bool]) -> None:
        async def watch() -> None:
            while not seen():
                self._news.clear()
                await self._news.wait()

        await asyncio.wait_for(watch(), _BACKSTOP)

    async def connected(self, count: int = 1) -> None:
        await self._until(lambda: len(self._writers) >= count)

    def says(self, data: bytes) -> None:
        self._writers[-1].write(data)

    async def gets(self, end: bytes) -> bytes:
        """Wait for *end*, and take everything that came up to and with it."""
        await self._until(lambda: end in self.got)
        head, _, rest = bytes(self.got).partition(end)
        self.got[:] = rest
        return head + end


def _client(
    kind: str,
    port: int,
    *,
    accepts: bool = True,
    forwarded: bool = True,
    extra: dict[str, Any] | None = None,
    **options: Any,
) -> Any:
    """A client of a one-client line at *port*, without a login or a settle read."""
    if kind == "telnet":
        return TelnetClient(
            "127.0.0.1",
            user="user",
            password=SecretStr("secret"),
            options=TelnetOptions(
                login=False,
                single_client_console=True,
                accepts_iac_nop=accepts,
                extra=_QUICK_OPEN | (extra or {}),
                **options,
            ),
            connect_port=port,
            forwarded=forwarded,
            release_quiet=0.01,
        )
    return ConsoleClient(
        "127.0.0.1",
        port,
        user="user",
        password=SecretStr("secret"),
        options=ConsoleOptions(
            server="srv",
            port=port,
            login=False,
            logout=False,
            settle=0,
            accepts_iac_nop=accepts,
            extra=_QUICK_OPEN | (extra or {}),
            **options,
        ),
        forwarded=forwarded,
        release_quiet=0.01,
    )


@asynccontextmanager
async def _line(kind: str, **options: Any) -> AsyncIterator[tuple[Any, _FarEnd]]:
    """An open client and the far end of its line."""
    async with _FarEnd() as far:
        client = _client(kind, far.port, **options)
        await client.connect(interactive=True)
        await far.connected()
        try:
            yield client, far
        finally:
            client.abort()
            await _all_released()


async def _hears(client: Any, far: _FarEnd, piece: bytes = b"x") -> None:
    """One piece of output, seen to have reached the client's reader."""
    far.says(piece)
    got = await asyncio.wait_for(client.reader.readexactly(len(piece)), _BACKSTOP)
    assert got == piece


async def _before_the_next_write(client: Any, far: _FarEnd) -> bytes:
    """What the client sent by itself until now: what stands before a write that follows.

    Written past otto, so the write itself renews nothing.
    """
    client.writer.write(b"END")
    return (await far.gets(b"END"))[:-3]


async def _use_up(client: Any, far: _FarEnd) -> None:
    """Have the line use its whole allowance, and show that it is used up."""
    client.writer.write(b"")
    for _ in range(_BOUND + 1):
        await _hears(client, far)
    sent = await _before_the_next_write(client, far)
    assert sent.replace(_NOP, b"") == b""
    await _hears(client, far)
    assert await _before_the_next_write(client, far) == b""


# ---------------------------------------------------------------------------
# A whole command, with a real shell behind a server that holds its output back
# ---------------------------------------------------------------------------


class _HoldingTelnetd:
    """A telnet server with a real bash, which sends no piece before the last one was answered.

    What a kernel does with small segments, made strict: here only ``ff f1``
    lets the next piece go. After something was typed the first two pieces are of
    one byte, so what ends the command comes after two answers at least. Every
    later piece is all there is by then, so a command stays far from the bound.
    """

    def __init__(self, home: str) -> None:
        self._home = home
        self._servers: list[asyncio.AbstractServer] = []
        self._ptys: list[Any] = []
        self._writers: list[asyncio.StreamWriter] = []
        self.held = 0
        """How many pieces waited for an answer and got it."""

    async def start(self) -> int:
        server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        self._servers.append(server)
        return server.sockets[0].getsockname()[1]

    async def close(self) -> None:
        for server in self._servers:
            server.close()
        for writer in self._writers:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()
        for pty in self._ptys:
            asyncio.get_running_loop().remove_reader(pty.controller)
            pty.close()

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._writers.append(writer)
        env = {"PATH": os.environ["PATH"], "HOME": self._home, "TERM": "dumb", "LC_ALL": "C"}
        pty = spawn_on_controlling_pty(["bash", "--norc", "--noprofile", "-i"], env=env)
        self._ptys.append(pty)
        printed = bytearray()
        parser, last, answered, sent = _Parser(), b"", True, 0

        def send() -> None:
            nonlocal answered, sent
            if printed and answered:
                size = 1 if sent < 2 else len(printed)
                writer.write(bytes(printed[:size]))
                del printed[:size]
                answered, sent = False, sent + 1

        def readable() -> None:
            try:
                data = os.read(pty.controller, 4096)
            except OSError:
                data = b""
            if not data:
                asyncio.get_running_loop().remove_reader(pty.controller)
                return
            printed.extend(data)
            send()

        asyncio.get_running_loop().add_reader(pty.controller, readable)
        with contextlib.suppress(ConnectionError):
            while data := await reader.read(4096):
                last = last[-1:] + data
                if _NOP in last:
                    answered = True
                    self.held += 1
                    last = b""
                typed = parser.feed(data)
                if typed:
                    sent = 0
                    os.write(pty.controller, typed)
                send()


class _LocalHop:
    """A hop whose forwards end on this machine: the port it listens on is the one it reaches."""

    async def forward_port(self, dest_host: str, dest_port: int) -> int:
        return dest_port

    def unforward_port(self, dest_host: str, dest_port: int) -> None: ...

    async def close(self) -> None: ...

    def abort(self) -> None: ...


def _host(term: str, port: int, *, telnet: bool, console: bool) -> UnixHost:
    """A host whose connections all go through a hop, with a value for each of its two."""
    host = UnixHost(
        ip="127.0.0.1",
        element=Element(name="h1"),
        creds=[Cred(login="user", password="secret")],
        valid_terms=list(_KINDS),
        term=term,
        telnet_options=TelnetOptions(
            port=port,
            login=False,
            echo_negotiation_timeout=0.1,
            accepts_iac_nop=telnet,
            extra=dict(_QUICK_OPEN),
        ),
        console_options=ConsoleOptions(
            server="srv",
            port=port,
            dial="direct",
            login=False,
            logout=False,
            settle=0,
            echo_negotiation_timeout=0.1,
            accepts_iac_nop=console,
            extra=dict(_QUICK_OPEN),
        ),
        release_quiet=0.01,
        log=LogMode.QUIET,
    )
    _through(host._connections, _LocalHop())
    return host


def _through(manager: ConnectionManager, hop: Any) -> None:
    manager._hop = hop
    manager._console_endpoint_factory = lambda: ConsoleEndpoint(server_ip="127.0.0.1", hop=hop)


@pytest.mark.parametrize("verb", ["run", "exec"])
@pytest.mark.parametrize("term", _KINDS)
async def test_the_next_piece_comes_only_after_the_two_bytes(term: str, verb: str):
    """Without the answer the first command never ends: the server waits for it."""
    with tempfile.TemporaryDirectory(prefix="otto-noop-") as home:
        telnetd = _HoldingTelnetd(home)
        host = _host(
            term, await telnetd.start(), telnet=term == "telnet", console=term == "console"
        )
        try:
            for count in range(3):
                before = telnetd.held
                done = await asyncio.wait_for(
                    getattr(host, verb)(f"echo first-{count}; echo second-{count}"), _BACKSTOP
                )
                output = (done.only if verb == "run" else done).output
                assert output.split() == [f"first-{count}", f"second-{count}"]
                assert telnetd.held - before >= 2
        finally:
            await host.close()
            await telnetd.close()


# ---------------------------------------------------------------------------
# Who is answered
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("through_a_hop", [False, True], ids=["direct", "forwarded"])
@pytest.mark.parametrize("value", [False, True], ids=["off", "on"])
@pytest.mark.parametrize("term", _KINDS)
async def test_the_route_and_the_own_setting_decide(term: str, value: bool, through_a_hop: bool):
    """The other connection of the same host holds the opposite value."""
    async with _FarEnd() as far:
        host = _host(
            term,
            far.port,
            telnet=value if term == "telnet" else not value,
            console=value if term == "console" else not value,
        )
        if not through_a_hop:
            _through(host._connections, None)
        client = await getattr(host._connections, term)()
        try:
            await far.connected()
            await _before_the_next_write(client, far)
            await _hears(client, far)
            sent = await _before_the_next_write(client, far)
        finally:
            await host.close()
    assert sent == (_NOP if value and through_a_hop else b"")


@pytest.mark.parametrize("value", [False, True], ids=["off", "on"])
@pytest.mark.parametrize("term", _KINDS)
async def test_an_interactive_login_is_answered_too(term: str, value: bool):
    """``login`` opens a stream of its own, and the user's own commands wait as long."""
    sent: list[bytes] = []
    async with _FarEnd() as far:

        async def bridge(
            *,
            write_remote: _BridgeWriter,
            read_remote: Callable[[], Awaitable[bytes]],
            **rest: Any,
        ) -> bool:
            await far.connected()
            for _ in range(2):
                await write_remote(b"END")
                sent.append(await far.gets(b"END"))
                far.says(b"x")
                assert await asyncio.wait_for(read_remote(), _BACKSTOP) == b"x"
            await write_remote(b"END")
            sent.append(await far.gets(b"END"))
            return False

        host = _host(term, far.port, telnet=value, console=value)
        with (
            patch.object(interact, "_run_bridge", new=bridge),
            patch.object(interact, "_session_log_path", return_value=None),
        ):
            try:
                await host.login()
            finally:
                await host.close()
        await _all_released()
    assert sent[1:] == [(_NOP if value else b"") + b"END"] * 2


class _DialledError(Exception):
    """The opener was asked to dial; nothing is opened."""


@pytest.mark.parametrize(
    ("opener", "dial", "through_a_hop"),
    [
        ("telnet", "", True),
        ("telnet", "", False),
        ("a named session", "", True),
        ("a named session", "", False),
        ("console", "ssh", True),
        ("console", "direct", True),
        ("console", "direct", False),
    ],
)
async def test_every_dial_says_whether_it_is_forwarded(
    opener: str, dial: str, through_a_hop: bool, monkeypatch: pytest.MonkeyPatch
):
    """A direct connection to a loopback address is not a forward."""
    asked: list[bool] = []

    async def dialled(*args: Any, forwarded: bool, **kwargs: Any) -> Any:
        asked.append(forwarded)
        raise _DialledError

    monkeypatch.setattr(telnet_mod, "open_telnet_connection", dialled)
    monkeypatch.setattr(console_mod, "open_telnet_connection", dialled)
    manager = ConnectionManager(
        ip="127.0.0.1",
        creds=[],
        term="console" if opener == "console" else "telnet",
        name="h1",
        host_id="h1",
        console_options=ConsoleOptions(server="srv", port=4001, dial=dial or "ssh"),
    )
    _through(manager, _LocalHop() if through_a_hop else None)
    opening = (
        session_manager(connections=manager, name="h1")._open_transport_session(named=True)
        if opener == "a named session"
        else getattr(manager, opener)()
    )
    with pytest.raises(_DialledError):
        await opening
    assert asked == [through_a_hop]


async def test_a_route_of_two_hops_is_a_forward_too():
    """otto, ``first``, ``second``, the device: the forward that is dialled starts at ``second``."""
    lab = Lab(name="two-hops")
    for name, hop in (("first", None), ("second", "first"), ("device", "second")):
        lab.add_host(
            UnixHost(
                ip="192.0.2.1",
                element=Element(name=name),
                creds=[Cred(login="u", password="p")],
                hop=hop,
                term="ssh" if name != "device" else "telnet",
                telnet_options=TelnetOptions(accepts_iac_nop=True),
                log=LogMode.QUIET,
            )
        )
    tunnels: list[Any] = []

    async def connect(*args: Any, tunnel: Any = None, **kwargs: Any) -> Any:
        tunnels.append(tunnel)
        made = MagicMock(spec=SSHClientConnection)
        made.forward_local_port = AsyncMock(
            return_value=MagicMock(get_port=MagicMock(return_value=4005))
        )
        return made

    dials = AsyncMock(side_effect=_DialledError)
    with (
        patch("asyncssh.connect", connect),
        patch.object(telnet_mod, "open_telnet_connection", dials),
        pytest.raises(_DialledError),
    ):
        await lab.hosts["device"]._connections.telnet()
    assert [tunnel is not None for tunnel in tunnels] == [False, True]
    given = dials.await_args.kwargs
    assert (given["port"], given["forwarded"], given["accepts_iac_nop"]) == (4005, True, True)


async def test_negotiation_alone_is_not_answered():
    """Only output is: else two ends that answer each other would never stop.

    The NUL that a server sends after a bare carriage return is no output either.
    """
    async with _line("telnet") as (client, far):
        await _hears(client, far, b"\r")
        assert await _before_the_next_write(client, far) == _NOP
        far.says(b"\x00\xff\xfb\x01")  # WILL ECHO
        # DO ECHO: it was read, and nothing was sent before that.
        assert await far.gets(b"\xff\xfd\x01") == b"\xff\xfd\x01"
        assert await _before_the_next_write(client, far) == b""
        await _hears(client, far)
        assert await _before_the_next_write(client, far) == _NOP


def _with_reader(reader_class: type, *, as_function: bool) -> Any:
    """A ``client_factory`` whose protocol reads through *reader_class*."""
    from telnetlib3.client import TelnetClient as LibraryClient

    class Made(LibraryClient):
        _reader_factory = reader_class

        def connection_made(self, transport: Any) -> None:
            super().connection_made(transport)
            if type(self.reader) is not reader_class:
                self.reader = reader_class()
                self.writer._reader = self.reader

    return functools.partial(Made) if as_function else Made


def _readers() -> dict[str, type]:
    """Readers of somebody else's, which happen to use the name that otto's reader does."""
    from telnetlib3.stream_reader import TelnetReader

    class Writable(TelnetReader):
        output_answers = None

    class ReadOnly(TelnetReader):
        @property
        def output_answers(self) -> None:
            return None

    class Raises(TelnetReader):
        @property
        def output_answers(self) -> None:
            raise RuntimeError("not for you")

    return {"plain": TelnetReader, "writable": Writable, "read-only": ReadOnly, "raises": Raises}


@contextlib.contextmanager
def _loop_errors() -> Iterator[list[dict[str, Any]]]:
    """What the loop would have reported as unhandled."""
    loop = asyncio.get_running_loop()
    before = loop.get_exception_handler()
    errors: list[dict[str, Any]] = []
    loop.set_exception_handler(lambda _loop, error: errors.append(error))
    try:
        yield errors
    finally:
        loop.set_exception_handler(before)


@pytest.mark.parametrize("forwarded", [True, False], ids=["forwarded", "direct"])
@pytest.mark.parametrize("as_function", [False, True], ids=["class", "function"])
@pytest.mark.parametrize("ours", [True, False], ids=["ours", "foreign"])
@pytest.mark.parametrize("name", ["plain", "writable", "read-only", "raises"])
async def test_the_reader_decides_not_the_factory(
    name: str, ours: bool, as_function: bool, forwarded: bool
):
    """A reader that is not otto's is left alone, from the open to the release, and is no error.

    One of otto's is answered whatever the class it was made from uses the name for.
    """
    from otto.host.nvt import _decoding_reader

    reader_class = _decoding_reader(_readers()[name]) if ours else _readers()[name]
    factory = _with_reader(reader_class, as_function=as_function)
    with _loop_errors() as errors:
        async with _FarEnd() as far:
            client = _client(
                "telnet", far.port, forwarded=forwarded, extra={"client_factory": factory}
            )
            await client.connect(interactive=True)
            reader = client.reader
            assert type(reader) is reader_class
            try:
                await far.connected()
                await _before_the_next_write(client, far)
                await _hears(client, far)
                sent = await _before_the_next_write(client, far)
                await _session_of(client).write_transport(data="typed\n")
                await far.gets(b"typed\r")
            finally:
                await client.close()
            await _all_released()
    assert sent == (_NOP if ours and forwarded else b"")
    assert ours or "output_answers" not in vars(reader)
    assert errors == []


# ---------------------------------------------------------------------------
# The bound, and what renews it
# ---------------------------------------------------------------------------


async def test_a_far_end_that_answers_every_noop_is_answered_64_times():
    """Its reply is changed text beside real output: an exact echo telnetlib3 would swallow."""
    async with _line("telnet") as (client, far):
        replies = [b"<unknown command>%d" % count for count in range(_BOUND + 1)]
        for reply in replies[:-1]:
            client.reader.feed_data(reply)  # one piece each, however the network would cut it
            assert await far.gets(_NOP) == _NOP
        client.reader.feed_data(replies[-1])
        said = b"".join(replies)
        assert await asyncio.wait_for(client.reader.readexactly(len(said)), _BACKSTOP) == said
        assert await _before_the_next_write(client, far) == b""
        client_session = TelnetSession(client.reader, client.writer, client=client)
        await client_session.write_transport(data="next\n")
        await far.gets(b"next\r")
        await _hears(client, far)
        assert await _before_the_next_write(client, far) == _NOP


async def test_typed_data_that_looks_like_the_two_bytes_stays_whole():
    """``FF F1`` typed by a user is data: the device gets it once, beside otto's own two bytes.

    The device's input is the same however the network cuts the stream,
    between the two bytes included.
    """
    async with _line("telnet") as (client, far):
        await _hears(client, far)
        client.writer.write(b"before" + _NOP + b"after")
        await _hears(client, far)
        client.writer.write(b"END")
        wire = await far.gets(b"END")
        assert wire == _NOP + b"before\xff" + _NOP + b"after" + _NOP + b"END"
        for cut in range(len(wire) + 1):
            device = _Parser()
            assert device.feed(wire[:cut]) + device.feed(wire[cut:]) == b"before\xff\xf1afterEND"


def _session_of(client: Any, **pacing: Any) -> TelnetSession:
    which = "console_client" if isinstance(client, ConsoleClient) else "client"
    return TelnetSession(client.reader, client.writer, **{which: client}, **pacing)


async def _by_session(client: Any) -> None:
    await _session_of(client).write_transport(data="typed\n")


async def _by_a_secret(client: Any) -> None:
    await _session_of(client).write_transport(data=SecretStr("typed"))


async def _by_the_console(client: Any) -> None:
    client._write(b"typed\r")


async def _interactive_writer(client: Any, *, paced: bool) -> _BridgeWriter:
    """What ``login`` writes with: the user's own keys, or the lines otto types for the user."""
    given: dict[str, Any] = {}

    async def bridge(**kwargs: Any) -> bool:
        given["keys"] = kwargs["write_remote"]
        return False

    async def hops(**kwargs: Any) -> None:
        given["lines"] = kwargs["write_remote"]

    with (
        patch.object(interact, "_run_bridge", new=bridge),
        patch.object(interact, "_replay_proxy_hops", new=hops),
        patch.object(interact, "_session_log_path", return_value=None),
    ):
        await interact.run_telnet_login(client=client, host_name="h")
    return given["lines" if paced else "keys"]


async def _by_the_users_keys(client: Any) -> None:
    await (await _interactive_writer(client, paced=False))(b"typed\r")


async def _by_ottos_lines_in_a_login(client: Any) -> None:
    await (await _interactive_writer(client, paced=True))(b"typed\r")


@pytest.mark.parametrize(
    ("kind", "types"),
    [
        ("telnet", _by_session),
        ("console", _by_session),
        ("telnet", _by_a_secret),
        ("console", _by_the_console),
        ("telnet", _by_the_users_keys),
        ("console", _by_the_users_keys),
        ("telnet", _by_ottos_lines_in_a_login),
    ],
)
async def test_each_write_renews_the_bound(kind: str, types: Callable[[Any], Awaitable[None]]):
    async with _line(kind) as (client, far):
        await _use_up(client, far)
        await types(client)
        await far.gets(b"typed\r")
        for _ in range(_BOUND + 1):
            await _hears(client, far)
        assert await _before_the_next_write(client, far) == _NOP * _BOUND


async def test_the_login_name_and_the_password_renew_the_bound():
    async with _line("telnet") as (client, far):
        await _use_up(client, far)
        login = asyncio.ensure_future(client.login())
        for prompt, answer in ((b"login:", b"user\r\n"), (b"Password:", b"secret\r\n")):
            far.says(prompt)
            # Used up, so nothing stands before the answer.
            assert await far.gets(answer) == answer
            for _ in range(_BOUND):
                far.says(b"z")
                assert await far.gets(_NOP) == _NOP
        await asyncio.wait_for(login, _BACKSTOP)


async def test_each_piece_of_a_paced_write_renews_the_bound():
    """Output that comes in the pause between two pieces uses the bound up, not the next piece's."""
    async with _line("telnet") as (client, far):
        session = _session_of(client, write_chunk_size=2)

        def output_in_the_pause(written: int, total: int) -> None:
            for _ in range(_BOUND + 1):
                client.reader.feed_data(b"x")

        session._write_progress = output_in_the_pause
        await session.write_transport(data="abcdef")
        nops = _NOP * _BOUND
        sent = await _before_the_next_write(client, far)
        assert sent == b"ab" + nops + b"cd" + nops + b"ef" + nops


async def _a_read(client: Any, far: _FarEnd) -> None:
    await _hears(client, far)


async def _a_window_size(client: Any, far: _FarEnd) -> None:
    from telnetlib3.telopt import NAWS

    client.writer.local_option[NAWS] = True
    client._send_naws(80, 24)


async def _a_negotiation(client: Any, far: _FarEnd) -> None:
    far.says(b"\xff\xfb\x01")
    await far.gets(b"\xff\xfd\x01")


async def _a_noop(client: Any, far: _FarEnd) -> None:
    client.writer.send_iac(_NOP)


@pytest.mark.parametrize("happens", [_a_read, _a_window_size, _a_negotiation, _a_noop])
async def test_nothing_else_renews_the_bound(
    happens: Callable[[Any, _FarEnd], Awaitable[None]],
):
    async with _line("telnet") as (client, far):
        await _use_up(client, far)
        await happens(client, far)
        await _before_the_next_write(client, far)
        await _hears(client, far)
        assert await _before_the_next_write(client, far) == b""


async def test_a_logout_on_a_released_line_renews_nothing_on_the_new_one():
    async with _line("console") as (client, far):
        old = client._take()
        client._release_ended(old.gate)
        await client.connect(interactive=True)
        await far.connected(2)
        await _use_up(client, far)
        client._write(b"\x04", old.writer)
        await far.gets(b"\x04")
        await _hears(client, far)
        assert await _before_the_next_write(client, far) == b""
        await client._release(old)


# ---------------------------------------------------------------------------
# When it holds its peace
# ---------------------------------------------------------------------------


async def test_nothing_is_sent_while_writes_wait():
    """Waiting bytes carry the acknowledgement themselves, and the bound is not touched."""
    async with _line("telnet") as (client, far):
        with patch.object(client.writer.transport, "get_write_buffer_size", lambda: 1):
            for _ in range(_BOUND + 1):
                await _hears(client, far)
            assert await _before_the_next_write(client, far) == b""
        for _ in range(_BOUND + 1):
            await _hears(client, far)
        assert await _before_the_next_write(client, far) == _NOP * _BOUND


def _output_in_the_release(monkeypatch: pytest.MonkeyPatch, far: _FarEnd) -> list[bytes]:
    """Have late output arrive before the release does its work; keep what was sent for it."""
    sent: list[bytes] = []
    really_release = telnet_mod.release_telnet_stream

    async def release(reader: Any, writer: Any, transport: Any, **kwargs: Any) -> None:
        reader.feed_data(b"late")
        writer.write(b"END")
        sent.append(await far.gets(b"END"))
        await really_release(reader, writer, transport, **kwargs)

    monkeypatch.setattr(telnet_mod, "release_telnet_stream", release)
    monkeypatch.setattr(console_mod, "release_telnet_stream", release)
    return sent


@pytest.mark.parametrize("kind", _KINDS)
async def test_nothing_is_sent_once_the_stream_is_taken(kind: str, monkeypatch: pytest.MonkeyPatch):
    """Output that arrives during the release is read, not answered; the next stream is."""
    async with _line(kind) as (client, far):
        old = client.reader
        sent = _output_in_the_release(monkeypatch, far)
        await client.close()
        assert sent == [b"END"]
        await client.connect(interactive=True)
        await far.connected(2)
        old.feed_data(b"later")
        assert await _before_the_next_write(client, far) == b""
        await _hears(client, far)
        assert await _before_the_next_write(client, far) == _NOP


@pytest.mark.parametrize("kind", _KINDS)
async def test_nothing_is_sent_once_the_client_was_aborted(kind: str):
    async with _line(kind) as (client, _far):
        reader, writer = client.reader, client.writer
        with patch.object(writer, "send_iac") as sends:
            reader.feed_data(b"x")
            assert sends.call_count == 1
            client.abort()
            reader.feed_data(b"late")
            assert sends.call_count == 1
        assert await asyncio.wait_for(reader.readexactly(5), _BACKSTOP) == b"xlate"


async def test_nothing_is_written_to_a_closing_transport():
    """The far end hung up, or the stream is closed from outside; what came is still read."""
    async with _line("telnet") as (client, _far):
        reader, transport = client.reader, client.writer.transport
        with patch.object(transport, "write") as writes:
            reader.feed_data(b"x")
            assert writes.call_args_list == [call(_NOP)]
            transport.close()
            reader.feed_data(b"late")
            assert writes.call_count == 1
        assert await asyncio.wait_for(reader.readexactly(5), _BACKSTOP) == b"xlate"


@pytest.mark.parametrize("ends", ["fails", "is-cancelled"])
async def test_nothing_is_sent_by_an_open_that_ended(ends: str, monkeypatch: pytest.MonkeyPatch):
    from telnetlib3.client import TelnetClient as LibraryClient

    made: list[Any] = []

    class Made(LibraryClient):
        def connection_made(self, transport: Any) -> None:
            super().connection_made(transport)
            made.append(self)

        def _check_negotiation_timer(self) -> None:
            """Never find the negotiation complete: the open is pending until the test ends it."""

    async with _FarEnd() as far:
        sent = _output_in_the_release(monkeypatch, far)
        opening = asyncio.ensure_future(
            open_telnet_connection(
                "127.0.0.1",
                port=far.port,
                encoding=False,
                forwarded=True,
                accepts_iac_nop=True,
                client_factory=Made,
            )
        )
        await far.connected()
        far.says(b"b")
        assert await far.gets(_NOP) == _NOP  # answered until then
        assert not made[0]._waiter_connected.done()
        if ends == "fails":
            made[0]._waiter_connected.set_exception(RuntimeError("the open fails"))
        else:
            opening.cancel()
        with pytest.raises(RuntimeError if ends == "fails" else asyncio.CancelledError):
            await asyncio.wait_for(opening, _BACKSTOP)
        await _all_released()
    assert sent == [b"END"]


@pytest.mark.parametrize("broken", ["send", "size-query"])
async def test_a_failed_answer_does_not_end_the_reading(broken: str):
    tried: list[tuple[Any, ...]] = []

    def fails(*args: Any) -> Any:
        tried.append(args)
        raise RuntimeError("no")

    async with _line("telnet") as (client, far):
        where = (
            (client.writer, "send_iac")
            if broken == "send"
            else (client.writer.transport, "get_write_buffer_size")
        )
        with patch.object(*where, fails):
            # A command between them makes two pieces of output of one read.
            far.says(b"one\xff\xf1two")
            assert await asyncio.wait_for(client.reader.readexactly(6), _BACKSTOP) == b"onetwo"
            assert len(tried) >= 2
        await _hears(client, far, b"three")
        assert (await _before_the_next_write(client, far)).endswith(_NOP)


async def test_a_release_still_knows_its_command():
    """The answer is no typing: a release can still wait for the end of the last command."""
    async with _line("telnet") as (client, far):
        exchange = MagicMock()
        client.await_command(exchange)
        await _hears(client, far)
        assert await _before_the_next_write(client, far) == _NOP
        assert client._exchange is exchange
        exchange.end.assert_not_called()
