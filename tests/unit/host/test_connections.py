"""Unit tests for ``ConnectionManager``'s credential-resolution surface.

``credentials`` / ``login_target`` / ``proxy_hops`` are the seam that lets a
proxied login (e.g. ``su``-only ``mysql``) authenticate the transport as its
directly-loginable ``via`` account while still tracking the *requested*
login. See :mod:`otto.host.login_proxy` for the chain-resolution semantics.

``ssh_as``/``sftp_as`` (spec 2026-09-01 §3) are a separate per-user
authentication surface: a directly-loginable cred opens its own cached
transport, keyed by login, distinct from the primary ``ssh()``/``sftp()``
slot that authenticates as ``login_target``.
"""

import asyncio
import inspect
from typing import Any
from unittest.mock import AsyncMock

import pytest
import telnetlib3
from asyncssh import SSHClientConnection
from pydantic import SecretStr

from otto.host.connections import ConnectionManager
from otto.host.login_proxy import Cred, LoginProxyError
from otto.host.options import ConsoleOptions, SshOptions, TelnetOptions
from otto.host.transport import HopTransportTornDownError
from tests.unit.host._sessions import session_manager

ADMIN = Cred(login="admin", password="hunter2")
MYSQL = Cred(login="mysql", password="sqlpw", proxy="su", via="admin")


def _mgr(creds):
    return ConnectionManager(ip="10.0.0.1", creds=creds, term="ssh", name="h1", host_id="h1")


def test_credentials_resolves_direct_cred_for_proxied_target():
    mgr = _mgr([MYSQL, ADMIN])
    assert mgr.credentials == ("admin", SecretStr("hunter2"))
    assert mgr.login_target == "mysql"
    assert [c.login for c in mgr.proxy_hops] == ["mysql"]


def test_credentials_plain_first_entry_default():
    mgr = _mgr([ADMIN, MYSQL])
    assert mgr.credentials == ("admin", SecretStr("hunter2"))
    assert mgr.login_target == "admin"
    assert mgr.proxy_hops == []


def test_credentials_empty_creds_loginless():
    mgr = _mgr([])
    assert mgr.credentials == ("", SecretStr(""))
    assert mgr.login_target == ""
    assert mgr.proxy_hops == []


def test_has_direct_cred_is_the_question_direct_cred_for_answers_by_raising():
    creds = [Cred(login="alice", password="pw"), Cred(login="root", proxy="su", via="alice")]
    mgr = _mgr(creds)
    assert mgr.has_direct_cred(user="alice") is True
    assert mgr.has_direct_cred(user="root") is False, "reachable only through a hop"
    with pytest.raises(LoginProxyError):
        mgr._direct_cred_for("root")


@pytest.mark.asyncio
async def test_ssh_as_opens_and_caches_per_user(monkeypatch):
    calls: list[str] = []

    async def fake_connect(ip, username, password, tunnel=None, **kw):
        calls.append(username)
        return AsyncMock(spec=SSHClientConnection, name=f"conn-{username}")

    mgr = _mgr(creds=[Cred(login="vagrant", password="v"), Cred(login="postgres", password="p")])
    monkeypatch.setattr("otto.host.connections.ssh_connect", fake_connect)
    c1 = await mgr.ssh_as(user="postgres")
    c2 = await mgr.ssh_as(user="postgres")
    assert c1 is c2  # cached
    assert calls == ["postgres"]  # authenticated AS postgres, once
    assert (await mgr.ssh()) is not c1  # primary connection is separate


@pytest.mark.asyncio
async def test_ssh_as_refuses_proxied_user():
    creds = [
        Cred(login="vagrant", password="v"),
        Cred(login="admin", password=None, proxy="su", via="vagrant"),
    ]
    mgr = _mgr(creds=creds)
    with pytest.raises(LoginProxyError, match="has no directly-loginable cred"):
        await mgr.ssh_as(user="admin")


@pytest.mark.asyncio
async def test_ssh_as_unknown_login_uses_resolve_chains_error():
    mgr = _mgr(creds=[Cred(login="vagrant", password="v")])
    with pytest.raises(LoginProxyError, match="unknown login"):
        await mgr.ssh_as(user="ghost")


@pytest.mark.asyncio
async def test_sftp_as_opens_over_ssh_as_and_caches_per_user(monkeypatch):
    async def fake_connect(ip, username, password, tunnel=None, **kw):
        conn = AsyncMock(spec=SSHClientConnection, name=f"conn-{username}")
        conn.start_sftp_client = AsyncMock(return_value=AsyncMock(name=f"sftp-{username}"))
        return conn

    mgr = _mgr(creds=[Cred(login="vagrant", password="v"), Cred(login="postgres", password="p")])
    monkeypatch.setattr("otto.host.connections.ssh_connect", fake_connect)
    s1 = await mgr.sftp_as(user="postgres")
    s2 = await mgr.sftp_as(user="postgres")
    assert s1 is s2
    conn = await mgr.ssh_as(user="postgres")
    conn.start_sftp_client.assert_called_once()


def test_connected_false_with_no_open_connections():
    mgr = _mgr(creds=[Cred(login="vagrant", password="v")])
    assert mgr.connected is False


def test_connected_true_with_only_a_per_user_ssh_conn():
    """A host whose only open transport is an ``ssh_as`` connection must still
    report ``connected`` — otherwise ``context.py``'s scope-exit close sweep
    filters it OUT (``remaining = [h for h in hosts if getattr(h, "_connected",
    True)]``, remote_host.py) and its per-user transport leaks forever."""
    mgr = _mgr(creds=[Cred(login="vagrant", password="v")])
    mgr._user_ssh_conns["vagrant"] = AsyncMock(name="conn-vagrant")
    assert mgr.connected is True


def test_connected_true_with_only_a_per_user_sftp_conn():
    mgr = _mgr(creds=[Cred(login="vagrant", password="v")])
    mgr._user_sftp_conns["vagrant"] = AsyncMock(name="sftp-vagrant")
    assert mgr.connected is True


# ---------------------------------------------------------------------------
# Per-protocol picks (spec 2026-09-13 cred-scope §4)
# ---------------------------------------------------------------------------

FTP_USER = Cred(login="ftpuser", password="ftp-only", protocols=["ftp"])
TELNET_ROOT = Cred(login="root", password="tn", protocols=["telnet"])


def test_transport_cred_for_ftp_is_the_scoped_cred_and_the_term_pick_is_untouched():
    # The ftp-scoped entry leads, so it is ftp's default and nothing else's:
    # over the ssh term it does not apply and the proxied `mysql` is the pick.
    mgr = _mgr([FTP_USER, MYSQL, ADMIN])
    assert mgr.transport_cred_for(protocol="ftp") == FTP_USER
    assert mgr.login_target_for(protocol="ftp") == "ftpuser"
    assert mgr.credentials == ("admin", SecretStr("hunter2"))
    assert mgr.login_target == "mysql"


def test_transport_cred_for_a_protocol_with_no_scoped_cred_is_the_direct_end_of_the_term_pick():
    mgr = _mgr([MYSQL, ADMIN])
    assert mgr.transport_cred_for(protocol="ftp") == ADMIN


def test_transport_cred_for_is_none_when_no_cred_applies():
    assert _mgr([]).transport_cred_for(protocol="ftp") is None
    assert _mgr([FTP_USER]).transport_cred_for(protocol="ssh") is None


def test_a_term_every_cred_is_scoped_away_from_is_loginless():
    """No raise and no substitution: the term's pick is the loginless ``""``.

    A ``--term`` override can select a term no entry applies to; the transport
    then fails at the far end naming the host (spec 2026-09-13 cred-scope §3.2).
    """
    mgr = _mgr([FTP_USER, TELNET_ROOT])
    assert mgr.login_target == ""
    assert mgr.credentials == ("", SecretStr(""))
    assert mgr.proxy_hops == []


def test_login_target_for_a_non_term_protocol_is_its_own_pick():
    mgr = _mgr([FTP_USER, ADMIN])
    assert mgr.login_target_for(protocol="ftp") == "ftpuser"
    assert mgr.login_target == "admin"


@pytest.mark.asyncio
async def test_ftp_authenticates_as_the_ftp_pick(monkeypatch):
    import aioftp

    seen: dict[str, object] = {}

    class FakeClient:
        def __init__(self, **kw):
            pass

        async def connect(self, host, port):
            seen["connect"] = (host, port)

        async def login(self, user, password):
            seen["login"] = (user, password)

    monkeypatch.setattr(aioftp, "Client", FakeClient)
    mgr = _mgr([FTP_USER, ADMIN])
    await mgr.ftp()
    assert seen["login"] == ("ftpuser", "ftp-only")


@pytest.mark.asyncio
async def test_ftp_closes_the_client_when_login_is_refused(monkeypatch):
    """A rejected login must not leak the just-connected client.

    ``self._ftp_conn`` is only assigned after ``login()`` succeeds, so a
    client that raises on login is otherwise referenced by nothing and never
    closed — see ``ConnectionManager.ftp()``'s try/except around ``login()``.
    """
    import aioftp

    closed = {"count": 0}

    class FakeClient:
        def __init__(self, **kw):
            pass

        async def connect(self, host, port):
            pass

        async def login(self, user, password):
            raise RuntimeError("530 Login incorrect")

        def close(self):
            closed["count"] += 1

    monkeypatch.setattr(aioftp, "Client", FakeClient)
    mgr = _mgr([FTP_USER, ADMIN])
    with pytest.raises(RuntimeError, match="530 Login incorrect"):
        await mgr.ftp()
    assert closed["count"] == 1
    assert mgr._ftp_conn is None


@pytest.mark.asyncio
async def test_a_refused_ftp_login_raises_an_otto_error_naming_the_login(monkeypatch):
    """aioftp's own StatusCodeError names no host, no login and not the protocol.

    Which is exactly what a reader needs on the failure scope makes likely:
    ftp picks its OWN cred, so the account that was refused is not necessarily
    the one the lab file reads as the host's login. The received status code
    stays in the message (530 is a wrong cred, 421 a wrong server); the
    password never appears in it.
    """
    import aioftp

    closed = {"count": 0}
    refusal = aioftp.errors.StatusCodeError(
        aioftp.Code("230"), aioftp.Code("530"), ["Login incorrect"]
    )

    class FakeClient:
        def __init__(self, **kw):
            pass

        async def connect(self, host, port):
            pass

        async def login(self, user, password):
            raise refusal

        def close(self):
            closed["count"] += 1

    monkeypatch.setattr(aioftp, "Client", FakeClient)
    mgr = _mgr([FTP_USER, ADMIN])
    with pytest.raises(LoginProxyError, match=r"h1: ftp login refused for 'ftpuser' \(530\)"):
        await mgr.ftp()
    assert closed["count"] == 1
    assert mgr._ftp_conn is None

    with pytest.raises(LoginProxyError) as caught:
        await mgr.ftp()
    assert caught.value.__cause__ is refusal, "the aioftp refusal must stay the cause"
    assert FTP_USER.password is not None
    secret = FTP_USER.password.get_secret_value()
    assert secret not in str(caught.value), "the password must never be in the message"


@pytest.mark.asyncio
async def test_an_abandoned_ftp_client_is_closed_and_never_handed_out_again(monkeypatch):
    import aioftp

    class FakeClient:
        def __init__(self, **kw):
            self.closed = False

        async def connect(self, host, port):
            pass

        async def login(self, user, password):
            pass

        def close(self):
            self.closed = True

    monkeypatch.setattr(aioftp, "Client", FakeClient)
    mgr = _mgr([ADMIN])
    first = await mgr.ftp()
    mgr.abandon_ftp(client=first)
    assert first.closed
    assert not mgr.connected

    second = await mgr.ftp()
    assert second is not first
    # A caller still holding the first client says so again, late: the client
    # opened since is not the one it means.
    mgr.abandon_ftp(client=first)
    assert await mgr.ftp() is second
    assert second.closed is False


@pytest.mark.parametrize("teardown", ["close", "abandon"])
@pytest.mark.asyncio
async def test_an_ftp_login_overtaken_by_a_teardown_is_closed_not_cached(monkeypatch, teardown):
    import aioftp

    logging_in, may_log_in = asyncio.Event(), asyncio.Event()
    clients = []

    class FakeClient:
        def __init__(self, **kw):
            self.closed = False
            clients.append(self)

        async def connect(self, host, port):
            pass

        async def login(self, user, password):
            logging_in.set()
            await may_log_in.wait()

        def close(self):
            self.closed = True

        async def quit(self):
            self.close()

    monkeypatch.setattr(aioftp, "Client", FakeClient)
    mgr = _mgr([ADMIN])
    opening = asyncio.ensure_future(mgr.ftp())
    waiting = asyncio.ensure_future(mgr.ftp())
    await logging_in.wait()
    if teardown == "close":
        await mgr.close()
    else:
        mgr.abandon()
    may_log_in.set()

    for overtaken in (opening, waiting):
        with pytest.raises(HopTransportTornDownError, match=r"h1: .*closed"):
            await overtaken
    assert [c.closed for c in clients] == [True], "the waiter must not dial at all"
    assert not mgr.connected

    # The manager itself stays usable, for a caller that starts afterwards.
    assert await mgr.ftp() is clients[-1]
    assert clients[-1].closed is False


@pytest.mark.asyncio
async def test_ssh_under_a_telnet_term_authenticates_as_the_ssh_pick(monkeypatch):
    seen: dict[str, object] = {}

    async def fake_ssh_connect(ip, username, password, tunnel=None, **kw):
        seen["auth"] = (username, password)
        return AsyncMock(spec=SSHClientConnection)

    monkeypatch.setattr("otto.host.connections.ssh_connect", fake_ssh_connect)
    ssh_ops = Cred(login="ops", password="ops-pw", protocols=["ssh"])
    mgr = ConnectionManager(
        ip="10.0.0.1", creds=[TELNET_ROOT, ssh_ops], term="telnet", name="h1", host_id="h1"
    )
    await mgr.ssh()
    assert seen["auth"] == ("ops", SecretStr("ops-pw"))
    assert mgr.login_target == "root"


@pytest.mark.asyncio
@pytest.mark.parametrize("opener", ["telnet", "console", "a named session"])
async def test_a_credential_that_cannot_be_resolved_opens_no_forward(opener):
    """The credential comes first: where to dial can open a forward through a jump."""
    term = "console" if opener == "console" else "telnet"
    mgr = ConnectionManager(
        ip="10.0.0.1",
        creds=[Cred(login="app", password="pw", proxy="su", via="nobody-declared")],
        term=term,
        name="h1",
        host_id="h1",
        console_options=ConsoleOptions(server="srv"),
    )
    target = "console_target" if opener == "console" else "telnet_target"
    asked = AsyncMock(side_effect=AssertionError("where to dial was asked"))
    setattr(mgr, target, asked)
    opening = (
        session_manager(connections=mgr, name="h1")._open_transport_session(named=True)
        if opener == "a named session"
        else getattr(mgr, opener)()
    )
    with pytest.raises(LoginProxyError):
        await opening
    asked.assert_not_awaited()


@pytest.mark.asyncio
async def test_ssh_as_resolves_against_ssh(monkeypatch):
    seen: dict[str, object] = {}

    async def fake_ssh_connect(ip, username, password, tunnel=None, **kw):
        seen["auth"] = (username, password)
        return AsyncMock(spec=SSHClientConnection)

    monkeypatch.setattr("otto.host.connections.ssh_connect", fake_ssh_connect)
    ssh_admin = Cred(login="admin", password="ssh-pw", protocols=["ssh"])
    mgr = _mgr([ADMIN, ssh_admin])
    await mgr.ssh_as(user="admin")
    assert seen["auth"] == ("admin", SecretStr("ssh-pw"))


def test_console_term_is_registered_for_both_families():
    from otto.host.connections import TERM_BACKENDS

    metadata = TERM_BACKENDS.peek(name="console").metadata
    assert metadata.host_families == frozenset({"unix", "embedded"})
    assert metadata.authenticates is True


def test_dials_host_distinguishes_console_from_ssh_and_telnet():
    from otto.host.connections import TERM_BACKENDS, register_term_backend

    assert TERM_BACKENDS.peek(name="ssh").metadata.dials_host is True
    assert TERM_BACKENDS.peek(name="telnet").metadata.dials_host is True
    assert TERM_BACKENDS.peek(name="console").metadata.dials_host is False
    with pytest.raises(ValueError, match="dials_host must be a bool"):
        register_term_backend(
            "bad-dials",
            ConnectionManager,
            host_families=frozenset({"unix"}),
            authenticates=True,
            dials_host="nope",
        )


# ---------------------------------------------------------------------------
# console term: addressing through the console server's endpoint
# ---------------------------------------------------------------------------


class _FakeHop:
    def __init__(self):
        self.forwards = []

    async def forward_port(self, dest_host, dest_port):
        self.forwards.append((dest_host, dest_port))
        return 50000 + len(self.forwards)

    def unforward_port(self, dest_host, dest_port):
        pass

    async def get_tunnel(self):
        raise AssertionError("not used")

    async def close(self):
        self.closed = True

    def abort(self):
        pass


def _console_mgr(dial, hop, **opts):
    from otto.host.connections import ConsoleEndpoint, TermContext
    from otto.host.options import ConsoleOptions

    ctx = TermContext(
        ip="10.0.0.9",
        creds=[],
        term="console",
        name="dev1",
        host_id="dev1",
        console_options=ConsoleOptions(server="test1", port=4001, dial=dial, **opts),
        console_endpoint=lambda: ConsoleEndpoint(server_ip="10.10.200.11", hop=hop),
    )
    return ConnectionManager.create(ctx)


@pytest.mark.asyncio
async def test_console_target_ssh_forwards_localhost_on_the_server():
    hop = _FakeHop()
    target = await _console_mgr("ssh", hop).console_target()
    assert (target.host, target.port) == ("localhost", 50001)
    assert hop.forwards == [("localhost", 4001)]


@pytest.mark.asyncio
async def test_console_target_direct_without_a_hop_dials_the_server_ip():
    target = await _console_mgr("direct", None).console_target()
    assert (target.host, target.port) == ("10.10.200.11", 4001)


@pytest.mark.asyncio
async def test_console_target_direct_through_the_servers_hop():
    hop = _FakeHop()
    target = await _console_mgr("direct", hop).console_target()
    assert target.host == "localhost"
    assert hop.forwards == [("10.10.200.11", 4001)]


@pytest.mark.asyncio
async def test_console_close_cascades_into_the_console_hop():
    hop = _FakeHop()
    mgr = _console_mgr("ssh", hop)
    await mgr.console_target()
    await mgr.close()
    assert hop.closed is True


@pytest.mark.asyncio
async def test_console_endpoint_is_resolved_once_and_only_when_dialled():
    calls = []
    hop = _FakeHop()

    def factory():
        from otto.host.connections import ConsoleEndpoint

        calls.append(1)
        return ConsoleEndpoint(server_ip="10.10.200.11", hop=hop)

    from otto.host.options import ConsoleOptions

    mgr = ConnectionManager(
        ip="10.0.0.9",
        creds=[],
        term="console",
        name="dev1",
        host_id="dev1",
        console_options=ConsoleOptions(server="test1", port=4001),
        console_endpoint=factory,
    )
    assert calls == []  # nothing is looked up at construction
    await mgr.console_target()
    await mgr.console_target()
    assert calls == [1]


@pytest.mark.asyncio
async def test_console_target_without_an_endpoint_names_the_host():
    from otto.host.options import ConsoleOptions

    mgr = ConnectionManager(
        ip="10.0.0.9",
        creds=[],
        term="console",
        name="dev1",
        host_id="dev1",
        console_options=ConsoleOptions(server="test1", port=4001),
    )
    with pytest.raises(RuntimeError, match="dev1: term 'console' needs a console endpoint"):
        await mgr.console_target()


class _FakeConsoleWriter:
    def __init__(self):
        self.closed = False
        self.transport = None

    def is_closing(self):
        return self.closed

    def close(self):
        self.closed = True


@pytest.mark.asyncio
async def test_console_opens_once_and_caches_the_live_client(monkeypatch):
    from otto.host import console as console_mod

    opened = []

    async def fake_open(self, interactive=False):
        opened.append((self.host, self.port, self.name, self.server))
        self.reader, self.writer = object(), _FakeConsoleWriter()

    monkeypatch.setattr(console_mod.ConsoleClient, "open", fake_open)
    mgr = _console_mgr("direct", None, login=False)
    first = await mgr.console()
    second = await mgr.console()
    assert first is second
    assert opened == [("10.10.200.11", 4001, "dev1", "test1")]
    assert mgr.connected is True
    await mgr.close()
    assert mgr.connected is False
    assert first.writer is None  # the client was closed by the manager


@pytest.mark.asyncio
async def test_console_dial_timeout_is_a_console_error_naming_the_console(monkeypatch):
    """The TCP dial is bounded by ``login_timeout`` inside ``ConsoleClient.open``.

    telnetlib3 enforces ``connect_timeout`` and raises ``ConnectionError`` when
    it fires; through ``console()`` that surfaces as a ConsoleError naming the
    host, server, port and dial mode, never the forwarded local port.
    """
    from otto.host.errors import ConsoleError

    seen = {}

    async def timed_out(host, **kw):
        seen.update(kw, host=host)
        raise ConnectionError(f"TCP connection to {host}:{kw['port']} timed out after 0.05s")

    monkeypatch.setattr("otto.host.console.open_telnet_connection", timed_out)
    hop = _FakeHop()
    mgr = _console_mgr("ssh", hop, login_timeout=0.05)
    with pytest.raises(
        ConsoleError, match=r"^dev1: console test1:4001 \(dial=ssh\) could not be dialled"
    ):
        await mgr.console()
    assert (seen["host"], seen["port"], seen["connect_timeout"]) == ("localhost", 50001, 0.05)
    assert mgr._console_conn is None


@pytest.mark.asyncio
async def test_console_dial_refused_is_a_console_error_naming_the_server(monkeypatch):
    from otto.host.errors import ConsoleError

    async def refused(host, **kw):
        raise ConnectionRefusedError(111, f"Connect call failed ('{host}', {kw['port']})")

    monkeypatch.setattr("otto.host.console.open_telnet_connection", refused)
    hop = _FakeHop()
    mgr = _console_mgr("ssh", hop)
    with pytest.raises(
        ConsoleError, match=r"dev1: console test1:4001 \(dial=ssh\) could not be dialled"
    ):
        await mgr.console()
    assert mgr._console_conn is None
    # The failed attempt's forward lives on the console hop; close() still
    # releases it.
    await mgr.close()
    assert hop.closed is True


class _BrokenHop(_FakeHop):
    async def forward_port(self, dest_host, dest_port):
        raise OSError(113, "No route to host")


@pytest.mark.asyncio
@pytest.mark.parametrize("dial", ["ssh", "direct"])
async def test_console_tunnel_failure_names_the_console_server(dial):
    from otto.host.errors import ConsoleError

    hop = _BrokenHop()
    mgr = _console_mgr(dial, hop)
    with pytest.raises(
        ConsoleError,
        match=(
            rf"^dev1: console test1:4001 \(dial={dial}\) could not tunnel to console server "
            r"'test1': \[Errno 113\] No route to host"
        ),
    ) as excinfo:
        await mgr.console_target()
    assert isinstance(excinfo.value.__cause__, OSError)
    await mgr.close()
    assert hop.closed is True


@pytest.mark.asyncio
async def test_console_login_failure_tears_the_client_down(monkeypatch):
    from otto.host import console as console_mod
    from otto.host.errors import ConsoleError

    writer = _FakeConsoleWriter()

    async def fake_open(self, interactive=False):
        self.reader, self.writer = object(), writer

    async def refuse(self):
        raise ConsoleError("scripted refusal")

    monkeypatch.setattr(console_mod.ConsoleClient, "open", fake_open)
    monkeypatch.setattr(console_mod.ConsoleClient, "login_sequence", refuse)
    mgr = _console_mgr("direct", None, logout=False)
    with pytest.raises(ConsoleError, match="scripted refusal"):
        await mgr.console()
    assert writer.closed is True
    assert mgr._console_conn is None


_MAXWAIT = inspect.signature(telnetlib3.open_connection).parameters["connect_maxwait"].default


class TestConnectAllowance:
    """The bounded waits one connect spends before the shell's readiness clock starts (#732)."""

    def _cm(self, term, **options):
        return ConnectionManager(
            ip="10.0.0.1",
            creds=[Cred(login="u", password="p")],
            term=term,
            name="h1",
            host_id="h1",
            **options,
        )

    def test_ssh_counts_only_a_set_connect_timeout(self):
        assert self._cm("ssh").connect_allowance() == 0.0
        assert self._cm("ssh", ssh_options=SshOptions(connect_timeout=5)).connect_allowance() == 5

    def test_telnet_counts_telnetlib3s_waits_and_the_echo_negotiation(self):
        # telnetlib3 waits up to connect_maxwait (3 s by default) for option
        # negotiation after the TCP connect, before otto's own DONT ECHO.
        cm = self._cm("telnet", telnet_options=TelnetOptions(connect_timeout=2.0))
        assert cm.connect_allowance() == 2.0 + _MAXWAIT + TelnetOptions().echo_negotiation_timeout

    def test_a_telnet_extra_maxwait_counts_as_it_applies(self):
        # connect_maxwait is telnetlib3's own kwarg, not a curated field, so
        # extra is where it lives; connect_timeout is a field and reads from it.
        opts = TelnetOptions(connect_timeout=6, extra={"connect_maxwait": 1})
        cm = self._cm("telnet", telnet_options=opts)
        assert cm.connect_allowance() == 6 + 1 + opts.echo_negotiation_timeout

    def test_a_named_term_overrides_the_active_one(self):
        assert (
            self._cm("ssh").connect_allowance(term="telnet")
            == _MAXWAIT + TelnetOptions().echo_negotiation_timeout
        )

    def test_a_console_counts_its_dial_and_its_prompt_and_refusal_waits_when_it_logs_in(self):
        opts = ConsoleOptions(server="s", port=1, login_timeout=4.0, settle=0.5)
        cm = self._cm("console", console_options=opts)
        # Dial bounded by login_timeout, then telnetlib3's negotiation, the
        # ECHO negotiation and the settle; then two prompts and, after a
        # failed handshake, the longer way out: one read plus the close's
        # logout (read, settle, read) outlasts the two refusal reads.
        dial = 4.0 + _MAXWAIT
        opened = dial + opts.echo_negotiation_timeout + 0.5
        assert cm.connect_allowance() == opened + 2 * 4.0 + (4.0 + 2 * 4.0 + 0.5)
        no_logout = ConsoleOptions(server="s", port=1, login_timeout=4.0, settle=0.5, logout=False)
        assert self._cm("console", console_options=no_logout).connect_allowance() == (
            opened + 2 * 4.0 + 2 * 4.0
        )
        quiet_opts = ConsoleOptions(server="s", port=1, login=False)
        quiet = self._cm("console", console_options=quiet_opts)
        assert quiet.connect_allowance() == (
            quiet_opts.login_timeout
            + _MAXWAIT
            + quiet_opts.echo_negotiation_timeout
            + quiet_opts.settle
        )

    def test_a_console_extra_connect_timeout_replaces_the_login_timeout_dial(self):
        opts = ConsoleOptions(server="s", port=1, login=False, extra={"connect_timeout": 1.0})
        cm = self._cm("console", console_options=opts)
        assert (
            cm.connect_allowance() == 1.0 + _MAXWAIT + opts.echo_negotiation_timeout + opts.settle
        )

    def test_an_unreadable_timeout_counts_nothing_rather_than_raising(self):
        telnet = TelnetOptions(extra={"connect_maxwait": object()})
        cm = self._cm("telnet", telnet_options=telnet)
        assert cm.connect_allowance() == telnet.echo_negotiation_timeout

    def test_only_a_console_that_logs_in_is_not_retried(self):
        assert self._cm("ssh").retries_failed_open() is True
        assert self._cm("ssh").retries_failed_open(term="telnet") is True
        logs_in = self._cm("console", console_options=ConsoleOptions(server="s", port=1))
        assert logs_in.retries_failed_open() is False
        quiet_opts = ConsoleOptions(server="s", port=1, login=False)
        assert self._cm("console", console_options=quiet_opts).retries_failed_open() is True

    def test_a_telnet_line_that_serves_one_client_is_not_retried(self):
        one = TelnetOptions(single_client_console=True)
        assert self._cm("telnet", telnet_options=one).retries_failed_open() is False
        # Asked about telnet from another active term, the answer is the same.
        assert self._cm("ssh", telnet_options=one).retries_failed_open(term="telnet") is False
        assert self._cm("ssh", telnet_options=one).retries_failed_open() is True
        many = TelnetOptions(single_client_console=False)
        assert self._cm("telnet", telnet_options=many).retries_failed_open() is True

    def test_an_unknown_term_counts_nothing(self):
        assert self._cm("ssh").connect_allowance(term="xmodem") == 0.0


@pytest.mark.parametrize(
    ("login", "logout"), [(True, True), (True, False), (False, True), (False, False)]
)
@pytest.mark.parametrize("term", ["ssh", "telnet", "console"])
def test_only_a_console_whose_options_log_in_and_out_never_keeps_its_shell(term, login, logout):
    """A console whose options skip the login or the logout may leave its shell to the next user."""
    console_options = ConsoleOptions(server="s", port=1, login=login, logout=logout)
    keeps = term == "console" and not (login and logout)

    def manager(active: str) -> ConnectionManager:
        return ConnectionManager(
            ip="10.0.0.1",
            creds=[Cred(login="u", password="p")],
            term=active,
            name="h1",
            host_id="h1",
            console_options=console_options,
        )

    assert manager(term).keeps_console_shell() is keeps
    # A named term overrides the active one.
    assert manager("ssh").keeps_console_shell(term=term) is keeps


class TestReleaseAllowance:
    """The bounded drain one release spends agrees with whether the release drains (#386)."""

    @staticmethod
    async def _real_close_drains(cm: ConnectionManager, term: str, monkeypatch) -> bool:
        """Close the real client *term* would use, over a fake stream; True if it drained."""
        from otto.host import telnet as telnet_mod
        from otto.host.console import ConsoleClient
        from otto.host.telnet import TelnetClient
        from tests.unit.host._telnet_fakes import RecordingReader, fake_stream

        drains: list[str] = []
        real = telnet_mod._drain_to_quiet

        async def spy(reader, deadline):
            drains.append("drain")
            return await real(reader, deadline)

        monkeypatch.setattr(telnet_mod, "_drain_to_quiet", spy)
        events: list[str] = []
        reader, writer, _ = fake_stream(events, RecordingReader(events, then="eof"))
        if term == "telnet":
            client: Any = TelnetClient("h", "u", None, options=cm.telnet_options)
        else:
            client = ConsoleClient(
                "localhost", 1, "u", None, options=cm.console_options, name="h1", server="s"
            )
        client._install(reader, writer)
        await client.close()
        assert events[-1] == "close", events  # released gracefully, not aborted
        return bool(drains)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("active", "term", "single_client"),
        [
            ("telnet", None, True),  # the active term by default
            ("ssh", "telnet", False),
            ("ssh", "telnet", True),
            ("ssh", "console", False),  # a console is single-client by nature
            ("telnet", "ssh", True),
        ],
        ids=["active-term", "telnet-shared", "telnet-single-client", "console", "ssh"],
    )
    async def test_release_allowance_matches_single_client_source(
        self, active, term, single_client, monkeypatch
    ):
        cm = ConnectionManager(
            ip="10.0.0.1",
            creds=[Cred(login="u", password="p")],
            term=active,
            name="h1",
            host_id="h1",
            telnet_options=TelnetOptions(single_client_console=single_client),
            console_options=ConsoleOptions(server="s", port=1, logout=False),
        )
        named = active if term is None else term
        # ssh has no telnet-framed client and so never drains.
        drains = named != "ssh" and await self._real_close_drains(cm, named, monkeypatch)
        assert cm.release_allowance(term=term) == (2.0 if drains else 0.0)
