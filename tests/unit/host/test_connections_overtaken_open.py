"""An open and a teardown of one ``ConnectionManager`` that overlap, for every connection it caches.

One rule for every slot: an open overtaken by ``close()`` or ``abandon()``
disposes of what it opened and raises, and no open is admitted while a
``close()`` is still draining. Without it the connection is cached on a manager
nobody will close again.
"""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import aioftp
import pytest

import otto.host.connections as connections_mod
import otto.host.console as console_mod
from otto.host.connections import ConnectionManager, ConsoleEndpoint
from otto.host.errors import ConsoleError
from otto.host.login_proxy import Cred
from otto.host.options import (
    ConsoleOptions,
    LocalPortForward,
    RemotePortForward,
    SocksForward,
    SshOptions,
)
from otto.host.session import SessionManager
from otto.host.transport import HopTransportTornDownError, _SshHopTransport

OPENS: dict[str, Callable[[ConnectionManager], Awaitable[Any]]] = {
    "ssh": lambda mgr: mgr.ssh(),
    "sftp": lambda mgr: mgr.sftp(),
    "ftp": lambda mgr: mgr.ftp(),
    "telnet": lambda mgr: mgr.telnet(),
    "console": lambda mgr: mgr.console(),
    "ssh_as": lambda mgr: mgr.ssh_as(user="u"),
    "sftp_as": lambda mgr: mgr.sftp_as(user="u"),
}


@dataclass
class _Wire:
    """Every connection the fakes opened, and the gate each open waits at."""

    opening: asyncio.Event = field(default_factory=asyncio.Event)
    may_open: asyncio.Event = field(default_factory=asyncio.Event)
    opened: "list[_Conn]" = field(default_factory=list)
    dials: int = 0
    gate_sftp: bool = False
    """Hold the sftp channel's open instead of the ssh connection's below it."""

    async def gate(self) -> None:
        self.opening.set()
        await self.may_open.wait()


class _Conn:
    """One fake connection of any protocol: it only knows whether it was let go of."""

    def __init__(self, wire: _Wire) -> None:
        self._wire = wire
        self.released = False
        self.drained = False
        self.alive = True
        self.answered = True
        wire.opened.append(self)

    # telnet, console and ftp
    async def connect(self, *_: Any) -> None:
        self._wire.dials += 1
        await self._wire.gate()

    async def login(self, *_: Any) -> None:
        pass

    async def quit(self) -> None:
        self.released = True

    # ssh
    async def start_sftp_client(self, **_: Any) -> "_Conn":
        if self._wire.gate_sftp:
            await self._wire.gate()
        if self.released:
            raise ConnectionError("the ssh connection below is gone")
        return _Conn(self._wire)

    async def wait_closed(self) -> None:
        pass

    def get_extra_info(self, name: str) -> None:
        return None

    # every protocol
    def abort(self) -> None:
        self.released = True
        self.alive = False

    def exit(self) -> None:
        self.released = True


class _LineConn(_Conn):
    """A telnet or console client, whose close is awaited."""

    async def close(self) -> None:
        self.drained = True
        self.abort()


class _SyncConn(_Conn):
    """An ssh connection or an ftp client, whose close is not awaited."""

    def close(self) -> None:
        self.abort()


@pytest.fixture
def wire(monkeypatch) -> _Wire:
    wire = _Wire()

    async def fake_ssh_connect(*_: Any, **__: Any) -> _Conn:
        wire.dials += 1
        if not wire.gate_sftp:
            await wire.gate()
        return _SyncConn(wire)

    monkeypatch.setattr(connections_mod, "ssh_connect", fake_ssh_connect)
    monkeypatch.setattr(connections_mod, "TelnetClient", lambda *_, **__: _LineConn(wire))
    monkeypatch.setattr(console_mod, "ConsoleClient", lambda *_, **__: _LineConn(wire))
    monkeypatch.setattr(aioftp, "Client", lambda **_: _SyncConn(wire))
    return wire


def _manager(**options: Any) -> ConnectionManager:
    return ConnectionManager(
        ip="10.0.0.1",
        creds=[Cred(login="u", password="p")],
        term="ssh",
        name="box",
        host_id="box",
        console_options=ConsoleOptions(server="cs", port=4001, dial="direct"),
        console_endpoint=lambda: ConsoleEndpoint(server_ip="10.0.0.2", hop=None),
        **options,
    )


def _draining_telnet(wire: _Wire) -> "tuple[_LineConn, asyncio.Event, asyncio.Event]":
    """Return a telnet client whose close waits, with its *draining* and *may_end* events."""
    draining, may_end = asyncio.Event(), asyncio.Event()

    class _Draining(_LineConn):
        async def close(self) -> None:
            draining.set()
            await may_end.wait()
            await super().close()

    return _Draining(wire), draining, may_end


class _Hop:
    """A hop transport that records what is asked of it."""

    def __init__(self, asked: list[str]) -> None:
        self.asked = asked

    async def get_tunnel(self) -> None:
        self.asked.append("tunnel")

    async def forward_port(self, dest_host: str, *, dest_port: int) -> int:
        self.asked.append(f"forward {dest_port}")
        return 40000

    async def close(self) -> None:
        self.asked.append("close")

    def abort(self) -> None:
        self.asked.append("abort")


async def _tear_down(mgr: ConnectionManager, teardown: str) -> None:
    if teardown == "close":
        await mgr.close()
    else:
        mgr.abandon()


@pytest.mark.asyncio
@pytest.mark.parametrize("teardown", ["close", "abandon"])
@pytest.mark.parametrize("protocol", OPENS)
async def test_an_overtaken_open_is_disposed_of_and_raises(wire, protocol, teardown):
    mgr = _manager()
    opening = asyncio.ensure_future(OPENS[protocol](mgr))
    waiting = asyncio.ensure_future(OPENS[protocol](mgr))
    await wire.opening.wait()
    await _tear_down(mgr, teardown)
    wire.may_open.set()

    for overtaken in (opening, waiting):
        with pytest.raises(HopTransportTornDownError, match=r"box: .*closed"):
            await overtaken
    assert wire.dials == 1, "the waiter must not dial at all"
    assert [conn.released for conn in wire.opened] == [True]
    if protocol in ("telnet", "console"):
        assert wire.opened[0].drained, "a line cut short is left at whatever it was showing"
    assert not mgr.connected

    # The manager stays usable, for a caller that starts afterwards.
    fresh = await OPENS[protocol](mgr)
    assert fresh is wire.opened[-1]
    assert not fresh.released
    assert mgr.connected


@pytest.mark.asyncio
@pytest.mark.parametrize("teardown", ["close", "abandon"])
@pytest.mark.parametrize("protocol", ["sftp", "sftp_as"])
async def test_an_overtaken_open_that_fails_reports_its_own_failure(wire, protocol, teardown):
    """The teardown took the ssh connection from under the channel: nothing is left, or cached."""
    wire.gate_sftp = True
    mgr = _manager()
    opening = asyncio.ensure_future(OPENS[protocol](mgr))
    await wire.opening.wait()
    await _tear_down(mgr, teardown)
    wire.may_open.set()

    with pytest.raises(ConnectionError, match="the ssh connection below is gone"):
        await opening
    assert all(conn.released for conn in wire.opened)
    assert not mgr.connected


@pytest.mark.asyncio
@pytest.mark.parametrize("protocol", OPENS)
async def test_no_open_is_admitted_while_a_close_is_draining(wire, protocol):
    wire.may_open.set()
    mgr = _manager()
    mgr._telnet_conn, draining, may_end = _draining_telnet(wire)
    closing = asyncio.ensure_future(mgr.close())
    await draining.wait()

    with pytest.raises(HopTransportTornDownError, match=r"box: .*being closed"):
        await OPENS[protocol](mgr)
    assert wire.dials == 0
    assert not mgr.connected

    may_end.set()
    await closing
    assert await OPENS[protocol](mgr) is wire.opened[-1]


@pytest.mark.asyncio
async def test_nothing_reaches_through_a_hop_while_a_close_is_draining(wire):
    """A tunnel or forward made then would outlive the close that lets go of the hop."""
    asked: list[str] = []
    mgr = _manager(hop=_Hop(asked))
    mgr._console_endpoint = ConsoleEndpoint(server_ip="10.0.0.2", hop=_Hop(asked))
    mgr._telnet_conn, draining, may_end = _draining_telnet(wire)
    closing = asyncio.ensure_future(mgr.close())
    await draining.wait()

    for reach in (
        lambda: mgr.forward_port(dest_port=9000),
        mgr.telnet_target,
        mgr.console_target,
    ):
        with pytest.raises(HopTransportTornDownError, match=r"box: .*being closed"):
            await reach()
    assert asked == []

    may_end.set()
    await closing


@pytest.mark.asyncio
async def test_a_second_close_waits_for_the_first_to_drain(wire):
    """Closing the hop under the first one's drain would cut the line it is draining."""
    asked: list[str] = []
    mgr = _manager(hop=_Hop(asked))
    mgr._telnet_conn, draining, may_end = _draining_telnet(wire)
    first = asyncio.ensure_future(mgr.close())
    await draining.wait()
    second = asyncio.ensure_future(mgr.close())
    await asyncio.sleep(0)
    assert asked == []
    assert not second.done()

    may_end.set()
    await asyncio.gather(first, second)
    assert wire.opened[0].drained
    assert set(asked) == {"close"}


@pytest.mark.asyncio
@pytest.mark.parametrize("protocol", ["ssh", "ssh_as"])
@pytest.mark.parametrize(
    "ending", ["the hook raises", "the hook raises after a teardown", "the caller is cancelled"]
)
async def test_an_ssh_connection_whose_post_connect_step_fails_is_closed(wire, protocol, ending):
    wire.may_open.set()
    in_hook, may_end = asyncio.Event(), asyncio.Event()

    async def hook(_conn: Any) -> None:
        in_hook.set()
        await may_end.wait()
        raise ValueError("the hook refused")

    mgr = _manager(ssh_options=SshOptions(post_connect=hook))
    opening = asyncio.ensure_future(OPENS[protocol](mgr))
    await in_hook.wait()
    if ending != "the caller is cancelled":
        if ending == "the hook raises after a teardown":
            mgr.abandon()
        may_end.set()
        with pytest.raises(ValueError, match="the hook refused"):
            await opening
    else:
        opening.cancel()
        with pytest.raises(asyncio.CancelledError):
            await opening
    assert [conn.released for conn in wire.opened] == [True]
    assert not mgr.connected


@pytest.mark.asyncio
@pytest.mark.parametrize("protocol", ["ssh", "ssh_as"])
@pytest.mark.parametrize("done", [[], ["local"], ["local", "remote"], ["local", "remote", "socks"]])
async def test_an_overtaken_ssh_connection_gets_no_more_forwards_and_no_hook(
    wire, monkeypatch, protocol, done
):
    """A closed host must not end up with a new listening port, or a hook run on it.

    The teardown comes in the last step of *done*, or in the handshake.
    """
    steps: list[str] = []
    in_last, may_go_on = asyncio.Event(), asyncio.Event()

    def step(name: str) -> Callable[..., Awaitable[None]]:
        async def run(*_: Any) -> None:
            steps.append(name)
            if steps == done:
                in_last.set()
                await may_go_on.wait()

        return run

    monkeypatch.setattr(_SyncConn, "forward_local_port", step("local"), raising=False)
    monkeypatch.setattr(_SyncConn, "forward_remote_port", step("remote"), raising=False)
    monkeypatch.setattr(_SyncConn, "forward_socks", step("socks"), raising=False)
    there = {"dest_host": "db", "dest_port": 5432}
    here = {"listen_host": "localhost", "listen_port": 0}
    mgr = _manager(
        ssh_options=SshOptions(
            local_forwards=[LocalPortForward(**here, **there)],
            remote_forwards=[RemotePortForward(**here, **there)],
            socks_forwards=[SocksForward(**here)],
            post_connect=step("hook"),
        )
    )
    opening = asyncio.ensure_future(OPENS[protocol](mgr))
    await wire.opening.wait()
    if done:
        wire.may_open.set()
        await in_last.wait()
    await mgr.close()
    wire.may_open.set()
    may_go_on.set()

    with pytest.raises(HopTransportTornDownError, match=r"box: .*closed"):
        await opening
    assert steps == done
    assert [conn.released for conn in wire.opened] == [True]


@pytest.mark.asyncio
async def test_an_overtaken_ftp_connection_sends_no_login(wire, monkeypatch):
    """Its server might never answer, and nothing would then close it."""
    logins: list[None] = []

    async def login(_conn: Any, *_: Any) -> None:
        logins.append(None)

    monkeypatch.setattr(_SyncConn, "login", login)
    mgr = _manager()
    opening = asyncio.ensure_future(mgr.ftp())
    await wire.opening.wait()
    await mgr.close()
    wire.may_open.set()
    with pytest.raises(HopTransportTornDownError, match=r"box: .*closed"):
        await opening
    assert logins == []


@pytest.mark.asyncio
@pytest.mark.parametrize("protocol", ["sftp", "sftp_as"])
async def test_an_sftp_channel_that_opens_late_is_not_cached(wire, protocol):
    """The channel can open after the teardown took its ssh connection and before that is gone."""
    wire.gate_sftp = True
    mgr = _manager()
    mgr._telnet_conn, draining, may_end = _draining_telnet(wire)
    opening = asyncio.ensure_future(OPENS[protocol](mgr))
    await wire.opening.wait()
    closing = asyncio.ensure_future(mgr.close())
    await draining.wait()
    wire.may_open.set()

    with pytest.raises(HopTransportTornDownError, match=r"box: .*closed"):
        await opening
    assert len(wire.opened) == 3, "premise: the channel did open"
    assert not mgr.connected
    may_end.set()
    await closing
    assert wire.opened[1].released, "the ssh connection the channel rides"


@pytest.mark.asyncio
async def test_a_refused_login_is_still_reported_when_a_teardown_follows_it(wire, monkeypatch):
    releasing, may_end = asyncio.Event(), asyncio.Event()

    class _Refused(_LineConn):
        async def connect(self, *_: Any) -> None:
            raise ConsoleError("login refused")

        async def close(self) -> None:
            releasing.set()
            await may_end.wait()

    monkeypatch.setattr(console_mod, "ConsoleClient", lambda *_, **__: _Refused(wire))
    mgr = _manager()
    opening = asyncio.ensure_future(mgr.console())
    await releasing.wait()
    mgr.abandon()
    may_end.set()
    with pytest.raises(ConsoleError, match="login refused"):
        await opening


@pytest.mark.asyncio
async def test_an_ftp_client_that_cannot_quit_is_closed_anyway(wire):
    class _NoQuit(_SyncConn):
        async def quit(self) -> None:
            raise ConnectionError("another command is on the line")

    mgr = _manager()
    mgr._ftp_conn = _NoQuit(wire)
    await mgr.close()
    assert wire.opened[0].released


@pytest.mark.asyncio
async def test_an_ftp_data_connection_does_not_reopen_the_hop_after_a_teardown(monkeypatch):
    """The hop is reusable, so it would open a new tunnel, which nobody closes."""

    async def connected(*_: Any, **__: Any) -> list[str]:
        return []

    monkeypatch.setattr(aioftp.Client, "connect", connected)
    monkeypatch.setattr(aioftp.Client, "login", connected)
    asked: list[str] = []
    mgr = _manager(hop=_Hop(asked))
    client = await mgr.ftp()
    mgr.abandon()
    asked.clear()

    with pytest.raises(HopTransportTornDownError, match=r"box: .*closed"):
        await client._open_connection("127.0.0.1", 50000)
    assert asked == []


@pytest.mark.asyncio
async def test_a_silent_ftp_server_does_not_hold_up_any_close(wire, monkeypatch):
    monkeypatch.setattr(connections_mod, "_FTP_QUIT_WAIT", 0.01)

    class _Silent(_SyncConn):
        async def quit(self) -> None:
            await asyncio.get_running_loop().create_future()

    mgr = _manager()
    mgr._ftp_conn = _Silent(wire)
    await asyncio.wait_for(asyncio.gather(mgr.close(), mgr.close()), timeout=5)
    assert wire.opened[0].released


@pytest.mark.asyncio
@pytest.mark.parametrize("teardown", ["close", "abandon"])
async def test_a_console_overtaken_while_its_tunnel_opens_says_so(wire, teardown):
    """Not that the console server could not be reached: nothing is wrong with it."""
    dialling, may_open = asyncio.Event(), asyncio.Event()

    async def factory(_visited: Any = None) -> _Conn:
        dialling.set()
        await may_open.wait()
        return _SyncConn(wire)

    mgr = _manager()
    mgr._console_endpoint = ConsoleEndpoint(server_ip="10.0.0.2", hop=_SshHopTransport(factory))
    opening = asyncio.ensure_future(mgr.console())
    await dialling.wait()
    await _tear_down(mgr, teardown)
    may_open.set()
    with pytest.raises(HopTransportTornDownError):
        await opening
    assert [conn.released for conn in wire.opened] == [True]


class _Handshake:
    """A session whose handshake waits, then fails or succeeds as told."""

    alive = True
    _retry_failed_handshake = True

    def __init__(self) -> None:
        self.started, self.may_end = asyncio.Event(), asyncio.Event()
        self.fails = False
        self.closed = False
        self.current_user = "u"

    async def _ensure_initialized(self) -> None:
        self.started.set()
        await self.may_end.wait()
        if self.fails:
            raise ConnectionError("the connection was lost")

    def _retries_named_open(self) -> bool:
        return True

    async def close(self) -> None:
        self.closed = True


class _Sessions:
    """A real session manager over *mgr*, whose sessions are :class:`_Handshake`."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, mgr: ConnectionManager) -> None:
        self.built: list[_Handshake] = []
        self.building = asyncio.Event()
        self.fails = False
        self.typed: list[str] = []
        self.mgr = SessionManager(connections=mgr, name="box", fold_log=lambda *_: None)
        monkeypatch.setattr(self.mgr, "_retry_backoff", 0)
        monkeypatch.setattr(self.mgr, "_open_transport_session", self._build)
        monkeypatch.setattr(self.mgr, "_seed_user", lambda *_: None)
        for step in ("_apply_login_proxy", "_apply_session_setup"):
            monkeypatch.setattr(self.mgr, step, self._typing(step))

    async def _build(self, **_: Any) -> _Handshake:
        session = _Handshake()
        session.fails = self.fails
        self.built.append(session)
        self.building.set()
        return session

    def _typing(self, step: str) -> Callable[..., Awaitable[None]]:
        async def typed(*_: Any, **__: Any) -> None:
            self.typed.append(step)

        return typed

    async def open_one(self, *, named: bool) -> Any:
        if named:
            return await self.mgr.open_session(name="s")
        return await self.mgr._ensure_session()


@pytest.mark.asyncio
@pytest.mark.parametrize("named", [False, True])
@pytest.mark.parametrize("fails", [True, False])
async def test_a_session_open_ends_with_the_connections_it_began_on(monkeypatch, named, fails):
    """It neither retries on, nor types into, nor is kept by, a manager a rebuild has dropped."""
    mgr = _manager()
    sessions = _Sessions(monkeypatch, mgr)
    sessions.fails = fails
    opening = asyncio.ensure_future(sessions.open_one(named=named))
    waiting = asyncio.ensure_future(sessions.open_one(named=named))
    await sessions.building.wait()
    await sessions.built[0].started.wait()
    mgr.abandon()
    sessions.built[0].may_end.set()

    for overtaken in (opening, waiting):
        with pytest.raises(HopTransportTornDownError, match=r"box: .*closed"):
            await overtaken
    assert [session.closed for session in sessions.built] == [True], "nothing is built anew"
    assert sessions.typed == []
    assert not sessions.mgr.has_live_sessions


@pytest.mark.asyncio
@pytest.mark.parametrize("named", [False, True])
async def test_a_session_overtaken_in_its_login_proxy_runs_no_setup(monkeypatch, named):
    proxying, may_end = asyncio.Event(), asyncio.Event()

    async def proxy(*_: Any, **__: Any) -> None:
        proxying.set()
        await may_end.wait()

    mgr = _manager()
    sessions = _Sessions(monkeypatch, mgr)
    monkeypatch.setattr(sessions.mgr, "_apply_login_proxy", proxy)
    opening = asyncio.ensure_future(sessions.open_one(named=named))
    await sessions.building.wait()
    sessions.built[0].may_end.set()
    await proxying.wait()
    mgr.abandon()
    may_end.set()
    with pytest.raises(HopTransportTornDownError, match=r"box: .*closed"):
        await opening
    assert sessions.typed == []
    assert sessions.built[0].closed


@pytest.mark.asyncio
@pytest.mark.parametrize("named", [False, True])
async def test_a_session_open_that_starts_during_a_close_is_refused(monkeypatch, wire, named):
    """Let through once the close is over, it would connect a host already unregistered."""
    mgr = _manager()
    mgr._telnet_conn, draining, may_end = _draining_telnet(wire)
    sessions = _Sessions(monkeypatch, mgr)
    first = asyncio.ensure_future(sessions.open_one(named=named))
    await sessions.building.wait()
    closing = asyncio.ensure_future(mgr.close())
    await draining.wait()
    with pytest.raises(HopTransportTornDownError, match=r"box: .*being closed"):
        await sessions.open_one(named=named)
    may_end.set()
    await closing
    sessions.built[0].may_end.set()
    with pytest.raises(HopTransportTornDownError):
        await first
    assert len(sessions.built) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("named", [False, True])
async def test_a_session_open_overtaken_while_it_releases_a_dead_one_builds_nothing(
    monkeypatch, named
):
    releasing, may_end = asyncio.Event(), asyncio.Event()

    class _Dead(_Handshake):
        alive = False

        @property
        def _session(self) -> "_Dead":
            return self  # a named session's handle and its session, in one

        async def close(self) -> None:
            releasing.set()
            await may_end.wait()

    mgr = _manager()
    sessions = _Sessions(monkeypatch, mgr)
    if named:
        sessions.mgr._named_sessions["s"] = _Dead()
    else:
        sessions.mgr._session = _Dead()
    opening = asyncio.ensure_future(sessions.open_one(named=named))
    await releasing.wait()
    mgr.abandon()
    may_end.set()
    with pytest.raises(HopTransportTornDownError, match=r"box: .*closed"):
        await opening
    assert sessions.built == []


@pytest.mark.asyncio
async def test_a_backend_that_skips_init_still_opens_its_sessions(monkeypatch):
    class _Bare(ConnectionManager):
        def __init__(self) -> None:
            pass

    sessions = _Sessions(monkeypatch, _Bare())
    opening = asyncio.ensure_future(sessions.mgr._ensure_session())
    await sessions.building.wait()
    sessions.built[0].may_end.set()
    assert await opening is sessions.built[0]


@pytest.mark.asyncio
async def test_a_cancelled_close_does_not_keep_the_manager_shut(wire):
    wire.may_open.set()
    draining = asyncio.Event()

    class _Stuck(_LineConn):
        async def close(self) -> None:
            draining.set()
            await asyncio.get_running_loop().create_future()

    mgr = _manager()
    mgr._telnet_conn = _Stuck(wire)
    closing = asyncio.ensure_future(mgr.close())
    await draining.wait()
    closing.cancel()
    with pytest.raises(asyncio.CancelledError):
        await closing

    assert await mgr.ssh() is wire.opened[-1]


@pytest.mark.asyncio
@pytest.mark.parametrize("teardown", ["close", "abandon"])
@pytest.mark.parametrize("protocol", ["telnet", "console"])
async def test_an_open_overtaken_while_it_releases_a_dead_client_never_dials(
    wire, protocol, teardown
):
    """A dial after the teardown would take a one-client line, and reopen a hop nobody closes."""
    wire.may_open.set()
    releasing, may_end = asyncio.Event(), asyncio.Event()

    class _Dead(_LineConn):
        async def close(self) -> None:
            releasing.set()
            await may_end.wait()

    mgr = _manager()
    dead = _Dead(wire)
    dead.alive = False
    setattr(mgr, f"_{protocol}_conn", dead)
    opening = asyncio.ensure_future(OPENS[protocol](mgr))
    await releasing.wait()
    tearing_down = asyncio.ensure_future(_tear_down(mgr, teardown))
    await asyncio.sleep(0)
    may_end.set()
    await tearing_down

    with pytest.raises(HopTransportTornDownError, match=r"box: .*closed"):
        await opening
    assert wire.dials == 0
    assert not mgr.connected
