"""
Tests for multi-hop connectivity (SSH tunneling through intermediate hosts).

Unit tests use mock tunnel factories and patch the transport entry points in
``otto.host.connections`` to verify hop wiring without real SSH connections.
"""

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from asyncssh import SSHClientConnection
from pydantic import SecretStr

from otto.host.connections import ConnectionManager, _WatchedClientFactory
from otto.host.element import Element
from otto.host.host_key_client import HostKeyCheck
from otto.host.login_proxy import Cred
from otto.host.options import LocalPortForward, NcOptions, SshOptions
from otto.host.transport import _SshHopTransport
from otto.host.unix_host import UnixHost
from otto.logger.mode import LogMode
from otto.result import CommandResult
from otto.utils import Status
from tests.unit.host._sessions import session_manager


def _check(alias: str, port: int) -> dict[str, Any]:
    """The host-key kwargs a default ``SshOptions`` on *port* sends for host *alias*.

    Built by the product's own builder, so the expectation is the same value
    object (host, port, the resolved file, the algorithm choice) the
    connection sends, not a restatement of it.
    """
    return HostKeyCheck.for_options(SshOptions(port=port), alias).connect_kwargs()


def _target_check(alias: str, port: int) -> dict[str, Any]:
    """:func:`_check` as a host's own connect sends it: its client factory watched (#1220).

    The watch compares by the factory it wraps, so the observer is a placeholder.
    """
    kwargs = _check(alias, port)
    return {
        **kwargs,
        "client_factory": _WatchedClientFactory(kwargs["client_factory"], lambda _conn: None),
    }


def _cs(
    *, command: str = "", output: str = "", status: Status = Status.Success, retcode: int = 0
) -> CommandResult:
    """Build a :class:`~otto.result.CommandResult` for the netcat-over-hop fakes.

    The nc backend reads command output from ``.value``; this keeps the old
    ``command=/output=/status=/retcode=`` keyword call shape, mapping ``output``
    onto ``value``.
    """
    return CommandResult(command=command, output=output, status=status, retcode=retcode)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def host() -> UnixHost:
    """A simple host with no hop."""
    return UnixHost(
        ip="10.0.0.1",
        element=Element(name="target"),
        creds=[Cred(login="user", password="pass")],
        log=LogMode.QUIET,
    )


@pytest.fixture
def hop_host() -> UnixHost:
    """A host configured with a hop."""
    return UnixHost(
        ip="10.0.0.2",
        element=Element(name="target"),
        creds=[Cred(login="user", password="pass")],
        hop="jumpbox",
        log=LogMode.QUIET,
    )


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------


class TestHopField:
    def test_default_hop_is_none(self, host: UnixHost):
        assert host.hop is None

    def test_hop_field_set(self, hop_host: UnixHost):
        assert hop_host.hop == "jumpbox"

    def test_no_tunnel_when_no_hop(self, host: UnixHost):
        assert not host._connections.has_tunnel

    def test_has_tunnel_when_hop_set(self, hop_host: UnixHost):
        assert hop_host._connections.has_tunnel


# ---------------------------------------------------------------------------
# ConnectionManager tunnel wiring
# ---------------------------------------------------------------------------


class TestConnectionManagerTunnel:
    def test_no_tunnel_factory_by_default(self):
        cm = ConnectionManager(
            ip="10.0.0.1",
            creds=[Cred(login="user", password="pass")],
            term="ssh",
            name="test",
            host_id="test",
        )
        assert not cm.has_tunnel

    def test_tunnel_factory_stored(self):
        factory = AsyncMock(return_value=MagicMock(spec=SSHClientConnection))
        cm = ConnectionManager(
            ip="10.0.0.1",
            creds=[Cred(login="user", password="pass")],
            term="ssh",
            name="test",
            host_id="test",
            hop=_SshHopTransport(factory),
        )
        assert cm.has_tunnel

    @pytest.mark.asyncio
    async def test_ensure_tunnel_calls_factory_once(self):
        mock_conn = MagicMock(spec=SSHClientConnection)
        factory = AsyncMock(return_value=mock_conn)
        cm = ConnectionManager(
            ip="10.0.0.1",
            creds=[Cred(login="user", password="pass")],
            term="ssh",
            name="test",
            host_id="test",
            hop=_SshHopTransport(factory),
        )
        tunnel1 = await cm._ensure_tunnel()
        tunnel2 = await cm._ensure_tunnel()
        assert tunnel1 is tunnel2
        factory.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_ssh_uses_tunnel(self):
        mock_tunnel = MagicMock(spec=SSHClientConnection)
        factory = AsyncMock(return_value=mock_tunnel)
        cm = ConnectionManager(
            ip="10.0.0.1",
            creds=[Cred(login="user", password="pass")],
            term="ssh",
            name="test",
            host_id="test",
            hop=_SshHopTransport(factory),
        )
        with patch("otto.host.connections.ssh_connect", new_callable=AsyncMock) as mock_connect:
            mock_ssh = MagicMock(spec=SSHClientConnection)
            mock_connect.return_value = mock_ssh
            result = await cm.ssh()
            mock_connect.assert_awaited_once_with(
                "10.0.0.1",
                username="user",
                password=SecretStr("pass"),
                tunnel=mock_tunnel,
                port=22,
                **_target_check("test", 22),
            )
            assert result is mock_ssh

    @pytest.mark.asyncio
    async def test_ssh_logs_the_redacted_connect_kwargs_and_the_negotiated_tuple(self, caplog):
        import logging

        cm = ConnectionManager(
            ip="10.0.0.1",
            creds=[Cred(login="user", password="s3cret")],
            term="ssh",
            name="legacy",
            host_id="legacy",
            ssh_options=SshOptions(kex_algs=["diffie-hellman-group1-sha1"]),
        )
        info = {
            "server_version": "SSH-2.0-dropbear_2012.55",
            "send_cipher": "aes256-ctr",
            "recv_cipher": "aes256-ctr",
            "send_mac": "hmac-sha1",
            "recv_mac": "hmac-sha1",
            "send_compression": "none",
            "recv_compression": "none",
        }
        with patch("otto.host.connections.ssh_connect", new_callable=AsyncMock) as mock_connect:
            mock_ssh = MagicMock(spec=SSHClientConnection)
            mock_ssh.get_extra_info.side_effect = lambda key, default=None: info.get(key, default)
            mock_connect.return_value = mock_ssh
            with caplog.at_level(logging.DEBUG, logger="otto.host.connections"):
                await cm.ssh()
        assert "legacy: asyncssh.connect('10.0.0.1') kwargs=" in caplog.text
        assert "'kex_algs': ['diffie-hellman-group1-sha1']" in caplog.text
        assert "s3cret" not in caplog.text
        negotiated_line = (
            "legacy: negotiated server='SSH-2.0-dropbear_2012.55' "
            "cipher=aes256-ctr/aes256-ctr mac=hmac-sha1/hmac-sha1 compression=none/none"
        )
        assert negotiated_line in caplog.text

        messages = [r.getMessage() for r in caplog.records]
        kwargs_index = next(
            i for i, m in enumerate(messages) if m.startswith("legacy: asyncssh.connect(")
        )
        negotiated_index = messages.index(negotiated_line)
        assert kwargs_index < negotiated_index

    @pytest.mark.asyncio
    async def test_ssh_no_tunnel_when_not_configured(self):
        cm = ConnectionManager(
            ip="10.0.0.1",
            creds=[Cred(login="user", password="pass")],
            term="ssh",
            name="test",
            host_id="test",
        )
        with patch("otto.host.connections.ssh_connect", new_callable=AsyncMock) as mock_connect:
            mock_ssh = MagicMock(spec=SSHClientConnection)
            mock_connect.return_value = mock_ssh
            await cm.ssh()
            mock_connect.assert_awaited_once_with(
                "10.0.0.1",
                username="user",
                password=SecretStr("pass"),
                tunnel=None,
                port=22,
                **_target_check("test", 22),
            )

    @pytest.mark.asyncio
    async def test_telnet_uses_port_forward_when_tunneled(self):
        mock_tunnel = MagicMock(spec=SSHClientConnection)
        mock_listener = MagicMock()
        mock_listener.get_port.return_value = 54321
        mock_tunnel.forward_local_port = AsyncMock(return_value=mock_listener)
        factory = AsyncMock(return_value=mock_tunnel)

        cm = ConnectionManager(
            ip="10.0.0.1",
            creds=[Cred(login="user", password="pass")],
            term="telnet",
            name="test",
            host_id="test",
            hop=_SshHopTransport(factory),
        )
        with patch("otto.host.connections.TelnetClient") as MockTelnet:  # noqa: N806 — CapWords for a class mock
            mock_tc = MagicMock()
            mock_tc.connect = AsyncMock()
            MockTelnet.return_value = mock_tc
            await cm.telnet()
            MockTelnet.assert_called_once()
            call_args = MockTelnet.call_args
            assert call_args.args == ("localhost",)
            assert call_args.kwargs["user"] == "user"
            assert call_args.kwargs["password"] == SecretStr("pass")
            assert call_args.kwargs["connect_port"] == 54321
            mock_tunnel.forward_local_port.assert_awaited_once_with("localhost", 0, "10.0.0.1", 23)

    @pytest.mark.asyncio
    async def test_hop_auth_resolves_against_ssh_regardless_of_the_hop_hosts_own_term(self):
        """A hop is always an SSH tunnel (spec 2026-09-13 cred-scope §4): the
        hop host's tunnel must authenticate with its ssh-scoped cred even
        though the hop host's own active term is telnet."""
        from otto.labs.loader import Lab

        seen: dict[str, object] = {}

        async def fake_connect(ip, *, username, password, **kw):
            seen["auth"] = (username, password)
            return MagicMock(spec=SSHClientConnection)

        with patch("asyncssh.connect", fake_connect):
            jumpbox = UnixHost(
                ip="10.10.0.1",
                element=Element(name="jumpbox"),
                creds=[
                    Cred(login="root", password="tn", protocols=["telnet"]),
                    Cred(login="ops", password="ops-pw", protocols=["ssh"]),
                ],
                term="telnet",
                log=LogMode.QUIET,
            )
            target = UnixHost(
                ip="10.10.0.2",
                element=Element(name="target"),
                creds=[Cred(login="user", password="pass")],
                hop="jumpbox",
                log=LogMode.QUIET,
            )

            transport = target._connections._hop
            assert transport is not None

            lab = Lab(name="hop_auth_test")
            lab.add_host(jumpbox)
            lab.add_host(target)

            await transport.get_tunnel()

        assert seen["auth"] == ("ops", "ops-pw")

    @pytest.mark.asyncio
    async def test_the_tunnel_connect_carries_the_hop_host_s_own_ssh_options(self, caplog):
        """A hop host's port, algorithm lists and keys used to be dropped on the
        floor: the tunnel connect passed ip, creds, the host-key check and tunnel,
        nothing else. A legacy jumpbox on port 2222 with SHA-1 kex is exactly
        the host that needs them. Also proves the hop path logs the same two
        DEBUG lines as every other connect, tagged with the hop chain — but
        applies NONE of the hop host's post-connect hook: a tunnel is a
        transport to the hop, not a session on it (see
        test_a_jumpbox_with_local_forwards_does_not_bind_them_on_its_tunnels
        for why that matters)."""
        import logging

        from otto.labs.loader import Lab

        info = {
            "server_version": "SSH-2.0-dropbear_2012.55",
            "send_cipher": "aes256-ctr",
            "recv_cipher": "aes256-ctr",
            "send_mac": "hmac-sha1",
            "recv_mac": "hmac-sha1",
            "send_compression": "none",
            "recv_compression": "none",
        }
        mock_ssh_conn = MagicMock(spec=SSHClientConnection)
        mock_ssh_conn.get_extra_info.side_effect = lambda key, default=None: info.get(key, default)
        with (
            patch("asyncssh.connect", AsyncMock(return_value=mock_ssh_conn)) as mock_connect,
            patch(
                "otto.host.options.SshOptions._apply_post_connect", new_callable=AsyncMock
            ) as mock_post_connect,
        ):
            jumpbox = UnixHost(
                ip="10.10.0.1",
                element=Element(name="jumpbox"),
                creds=[Cred(login="admin", password="secret")],
                ssh_options=SshOptions(port=2222, kex_algs=["diffie-hellman-group14-sha1"]),
                log=LogMode.QUIET,
            )
            target = UnixHost(
                ip="10.10.0.2",
                element=Element(name="target"),
                creds=[Cred(login="user", password="pass")],
                hop="jumpbox",
                log=LogMode.QUIET,
            )
            lab = Lab(name="hop_options")
            lab.add_host(jumpbox)
            lab.add_host(target)
            # connect_and_describe (the two tagged DEBUG lines) lives in
            # connections.py and logs through ITS OWN module logger even when
            # called from the hop factory here; "otto.host" is the lowest
            # common ancestor of otto.host.remote_host (the "Opening SSH
            # tunnel..." line) and otto.host.connections (the two lines this
            # test asserts on).
            with caplog.at_level(logging.DEBUG, logger="otto.host"):
                result = await target._connections._hop.get_tunnel()

        assert result is mock_ssh_conn
        mock_connect.assert_awaited_once_with(
            "10.10.0.1",
            username="admin",
            password="secret",
            passphrase=None,
            tunnel=None,
            port=2222,
            **_check("jumpbox", 2222),
            kex_algs=["diffie-hellman-group14-sha1"],
        )
        mock_post_connect.assert_not_awaited()

        messages = [r.getMessage() for r in caplog.records]
        assert any(
            m.startswith("target via jumpbox: asyncssh.connect('10.10.0.1') kwargs=")
            for m in messages
        )
        assert any(m.startswith("target via jumpbox: negotiated ") for m in messages)

    @pytest.mark.asyncio
    async def test_a_jumpbox_with_local_forwards_does_not_bind_them_on_its_tunnels(self):
        """I1: a jumpbox host record's local_forwards belongs to the jumpbox's
        OWN ssh() session, not to the per-target tunnel connections opened
        through it as a hop. Before the fix, connect_and_describe ran the hop
        host's post-connect hook (including forward_local_port) on every
        hopped target's tunnel — a jumpbox with a FIXED local_forwards port
        would try to bind that port once per target, and the second target's
        tunnel would fail with 'address in use'. Two targets hop through one
        jumpbox whose ssh_options declares a fixed local_forward; both must
        open their tunnels and forward_local_port must never be awaited on
        either tunnel connection."""
        from otto.labs.loader import Lab

        jumpbox = UnixHost(
            ip="10.10.0.1",
            element=Element(name="jumpbox"),
            creds=[Cred(login="admin", password="secret")],
            ssh_options=SshOptions(
                local_forwards=[
                    LocalPortForward(
                        listen_host="127.0.0.1",
                        listen_port=9999,
                        dest_host="10.20.0.5",
                        dest_port=80,
                    )
                ]
            ),
            log=LogMode.QUIET,
        )
        target1 = UnixHost(
            ip="10.10.0.2",
            element=Element(name="target1"),
            creds=[Cred(login="user", password="pass")],
            hop="jumpbox",
            log=LogMode.QUIET,
        )
        target2 = UnixHost(
            ip="10.10.0.3",
            element=Element(name="target2"),
            creds=[Cred(login="user", password="pass")],
            hop="jumpbox",
            log=LogMode.QUIET,
        )
        lab = Lab(name="hop_local_forwards")
        lab.add_host(jumpbox)
        lab.add_host(target1)
        lab.add_host(target2)

        opened: list[Any] = []

        async def fake_ssh_connect(*args: object, **kwargs: object) -> Any:
            conn = AsyncMock(spec=SSHClientConnection)
            opened.append(conn)
            return conn

        with patch("otto.host.connections.ssh_connect", side_effect=fake_ssh_connect):
            conn1 = await target1._connections._hop.get_tunnel()
            conn2 = await target2._connections._hop.get_tunnel()

        assert conn1 is not conn2
        assert len(opened) == 2
        for conn in opened:
            conn.forward_local_port.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_named_telnet_session_dials_the_forward_not_the_devices_own_address(self):
        """``open_session`` must reach a hop-fronted console THROUGH the hop.

        This is the exec pool: ``UnixHost.exec`` on a telnet host, and every nc
        transfer built on it, is served by ``open_session`` — not by the
        ``ConnectionManager.telnet()`` path the default session uses. Those two
        were separately deciding where to dial, and only one of them knew about
        the hop. ``open_session`` passed ``connections.ip`` with no
        ``connect_port``, which for a device behind a hop is not a route to the
        device at all. Measured against bb1350 (2026-08-21), when the bed guests
        still carried ``ip = 127.0.0.1`` because a QEMU hostfwd bound test1's
        loopback and the literal address was therefore the machine running otto:
        ``run`` returned ``RUN-OK`` while ``exec`` raised
        ``ConnectionRefusedError [Errno 111] Connect call failed ('127.0.0.1',
        2335)`` — a live guest, an unusable exec, and no error anywhere naming
        the hop. The constructed host below is that measurement's host, kept as
        it was measured; the guests have since moved onto real TAP NICs, where
        the literal dial reaches nothing instead of reaching the wrong machine,
        and the seam under test is the same one either way.

        Asserted on the CONSTRUCTOR ARGUMENTS, because the target is chosen
        there and nowhere else; a test on the resulting session would pass
        against a client pointed anywhere that happened to answer.
        """
        mock_tunnel = MagicMock(spec=SSHClientConnection)
        mock_listener = MagicMock()
        mock_listener.get_port.return_value = 54321
        mock_tunnel.forward_local_port = AsyncMock(return_value=mock_listener)

        cm = ConnectionManager(
            ip="127.0.0.1",
            creds=[Cred(login="root", password="otto")],
            term="telnet",
            name="bb1350",
            host_id="bb1350",
            hop=_SshHopTransport(AsyncMock(return_value=mock_tunnel)),
        )
        cm.telnet_options.port = 2335

        mgr = session_manager(connections=cm, name="bb1350")
        with (
            patch("otto.host.connections.TelnetClient") as MockTelnet,  # noqa: N806 — CapWords for a class mock
            patch("otto.host.session.TelnetSession") as MockSession,  # noqa: N806 — CapWords for a class mock
        ):
            mock_tc = MagicMock()
            mock_tc.connect = AsyncMock()
            mock_tc.options.write_chunk_size = None
            mock_tc.options.write_chunk_delay = None
            MockTelnet.return_value = mock_tc
            shell = MockSession.return_value
            shell._ensure_initialized = AsyncMock()
            shell.close = AsyncMock()
            shell.reached_by_switch = False  # a direct login: no shell under it to guard against
            await mgr.open_session(name="__exec_pool_1__")

        MockTelnet.assert_called_once()
        call = MockTelnet.call_args
        assert call.args == ("localhost",), (
            f"the exec pool dialed {call.args!r} — the guest's own address, not the forward"
        )
        assert call.kwargs["connect_port"] == 54321
        mock_tunnel.forward_local_port.assert_awaited_once_with("localhost", 0, "127.0.0.1", 2335)

    @pytest.mark.asyncio
    async def test_telnet_reconnect_does_not_take_a_second_forward(self):
        """A dropped telnet session must not cost a listener.

        ``telnet()`` rebuilds when the cached client reports ``alive`` false,
        and the rebuild runs the same ``_forward_port`` call as the first
        connect. Before forwards were cached that appended a second listener
        for port 23, held until the host closed — one leaked listening socket
        per reconnect, on a path whose whole job is surviving reconnects.

        Reuse is correct here because what died is the TCP session, not the
        route: the forward opens its channel to the destination when a local
        connection is accepted, so the new client's connect is carried by the
        existing listener.
        """
        mock_tunnel = MagicMock(spec=SSHClientConnection)
        mock_listener = MagicMock()
        mock_listener.get_port.return_value = 54321
        mock_tunnel.forward_local_port = AsyncMock(return_value=mock_listener)

        cm = ConnectionManager(
            ip="10.0.0.1",
            creds=[Cred(login="user", password="pass")],
            term="telnet",
            name="test",
            host_id="test",
            hop=_SshHopTransport(AsyncMock(return_value=mock_tunnel)),
        )
        with patch("otto.host.connections.TelnetClient") as MockTelnet:  # noqa: N806 — CapWords for a class mock
            dead, fresh = MagicMock(), MagicMock()
            dead.connect, fresh.connect = AsyncMock(), AsyncMock()
            dead.close = AsyncMock()
            dead.alive = False
            fresh.alive = True
            MockTelnet.side_effect = [dead, fresh]

            assert await cm.telnet() is dead
            assert await cm.telnet() is fresh, "the stale client was not rebuilt"

        assert MockTelnet.call_count == 2
        mock_tunnel.forward_local_port.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_ftp_uses_tunneled_client_when_hop_present(self):
        from otto.host.connections import TunneledFtpClient

        mock_tunnel = MagicMock(spec=SSHClientConnection)
        mock_listener = MagicMock()
        mock_listener.get_port.return_value = 54322
        mock_tunnel.forward_local_port = AsyncMock(return_value=mock_listener)
        factory = AsyncMock(return_value=mock_tunnel)

        hop = _SshHopTransport(factory)
        cm = ConnectionManager(
            ip="10.0.0.1",
            creds=[Cred(login="user", password="pass")],
            term="ssh",
            name="test",
            host_id="test",
            hop=hop,
        )
        with (
            patch.object(TunneledFtpClient, "connect", new_callable=AsyncMock) as mock_connect,
            patch.object(TunneledFtpClient, "login", new_callable=AsyncMock),
        ):
            result = await cm.ftp()
            assert isinstance(result, TunneledFtpClient)
            mock_connect.assert_awaited_once_with("localhost", 54322)
            mock_tunnel.forward_local_port.assert_awaited_once_with("localhost", 0, "10.0.0.1", 21)

    @pytest.mark.asyncio
    async def test_forward_port_public_api(self):
        mock_tunnel = MagicMock(spec=SSHClientConnection)
        mock_listener = MagicMock()
        mock_listener.get_port.return_value = 55555
        mock_tunnel.forward_local_port = AsyncMock(return_value=mock_listener)
        factory = AsyncMock(return_value=mock_tunnel)

        cm = ConnectionManager(
            ip="10.0.0.1",
            creds=[Cred(login="user", password="pass")],
            term="ssh",
            name="test",
            host_id="test",
            hop=_SshHopTransport(factory),
        )
        port = await cm.forward_port(dest_port=8080)
        assert port == 55555
        mock_tunnel.forward_local_port.assert_awaited_once_with("localhost", 0, "10.0.0.1", 8080)

    @pytest.mark.asyncio
    async def test_forward_port_raises_without_tunnel(self):
        cm = ConnectionManager(
            ip="10.0.0.1",
            creds=[Cred(login="user", password="pass")],
            term="ssh",
            name="test",
            host_id="test",
        )
        with pytest.raises(RuntimeError, match="requires a tunnel"):
            await cm.forward_port(dest_port=8080)


# ---------------------------------------------------------------------------
# TunneledFtpClient data port forwarding
# ---------------------------------------------------------------------------


class TestTunneledFtpClient:
    @pytest.mark.asyncio
    async def test_open_connection_forwards_data_port(self):
        """_open_connection opens a direct SSH channel to the PASV data port."""
        from otto.host.connections import TunneledFtpClient

        mock_conn = MagicMock()
        mock_conn.open_connection = AsyncMock(return_value=(MagicMock(), MagicMock()))
        mock_hop = MagicMock()
        mock_hop.get_tunnel = AsyncMock(return_value=mock_conn)

        client = TunneledFtpClient(hop=mock_hop, dest_host="10.0.0.1")
        client._tunnel_data = True  # Simulate post-connect state

        await client._open_connection("10.0.0.1", 7725)

        mock_hop.get_tunnel.assert_awaited_once()
        # Should open a direct channel to the PASV data port via the tunnel —
        # no local listener, no proxied socket pair.
        mock_conn.open_connection.assert_awaited_once_with("10.0.0.1", 7725)

    @pytest.mark.asyncio
    async def test_open_connection_uses_dest_host_not_pasv_host(self):
        """Even if PASV returns a different IP (e.g. 0.0.0.0), we connect to dest_host."""
        from otto.host.connections import TunneledFtpClient

        mock_conn = MagicMock()
        mock_conn.open_connection = AsyncMock(return_value=(MagicMock(), MagicMock()))
        mock_hop = MagicMock()
        mock_hop.get_tunnel = AsyncMock(return_value=mock_conn)

        client = TunneledFtpClient(hop=mock_hop, dest_host="10.0.0.1")
        client._tunnel_data = True  # Simulate post-connect state

        # PASV response might return 0.0.0.0 — we ignore that and use dest_host
        await client._open_connection("0.0.0.0", 9999)

        mock_conn.open_connection.assert_awaited_once_with("10.0.0.1", 9999)

    @pytest.mark.asyncio
    async def test_open_connection_passthrough_before_connect(self):
        """Before connect(), _open_connection passes through to super (control connection)."""
        from otto.host.connections import TunneledFtpClient

        mock_hop = MagicMock()
        mock_hop.forward_port = AsyncMock()

        client = TunneledFtpClient(hop=mock_hop, dest_host="10.0.0.1")
        # _tunnel_data is False by default (pre-connect)

        with patch("aioftp.Client._open_connection", new_callable=AsyncMock) as mock_super:
            mock_super.return_value = (MagicMock(), MagicMock())
            await client._open_connection("localhost", 54321)

            # Should NOT forward — just pass through to super
            mock_hop.forward_port.assert_not_awaited()
            mock_super.assert_awaited_once_with("localhost", 54321)


# ---------------------------------------------------------------------------
# Close / cleanup
# ---------------------------------------------------------------------------


class TestTunnelCleanup:
    @pytest.mark.asyncio
    async def test_close_cleans_up_tunnel(self):
        mock_tunnel = MagicMock(spec=SSHClientConnection)
        mock_tunnel.close = MagicMock()
        mock_tunnel.wait_closed = AsyncMock()
        factory = AsyncMock(return_value=mock_tunnel)

        cm = ConnectionManager(
            ip="10.0.0.1",
            creds=[Cred(login="user", password="pass")],
            term="ssh",
            name="test",
            host_id="test",
            hop=_SshHopTransport(factory),
        )
        # Establish the tunnel
        await cm._ensure_tunnel()
        await cm.close()
        mock_tunnel.close.assert_called_once()
        mock_tunnel.wait_closed.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_close_cleans_up_port_forwards(self):
        mock_tunnel = MagicMock(spec=SSHClientConnection)
        mock_listener = MagicMock()
        mock_listener.get_port.return_value = 54321
        mock_listener.close = MagicMock()
        mock_tunnel.forward_local_port = AsyncMock(return_value=mock_listener)
        mock_tunnel.close = MagicMock()
        mock_tunnel.wait_closed = AsyncMock()
        factory = AsyncMock(return_value=mock_tunnel)

        cm = ConnectionManager(
            ip="10.0.0.1",
            creds=[Cred(login="user", password="pass")],
            term="ssh",
            name="test",
            host_id="test",
            hop=_SshHopTransport(factory),
        )
        await cm.forward_port(dest_port=8080)
        await cm.close()
        mock_listener.close.assert_called_once()


# ---------------------------------------------------------------------------
# Rebuild connections (CLI --hop support)
# ---------------------------------------------------------------------------


class TestRebuildConnections:
    def test_rebuild_adds_tunnel(self):
        host = UnixHost(
            ip="10.0.0.1",
            element=Element(name="target"),
            creds=[Cred(login="user", password="pass")],
            log=LogMode.QUIET,
        )
        assert not host._connections.has_tunnel

        host.hop = "some_hop"
        host.rebuild_connections()
        assert host._connections.has_tunnel

    def test_rebuild_removes_tunnel(self):
        host = UnixHost(
            ip="10.0.0.1",
            element=Element(name="target"),
            creds=[Cred(login="user", password="pass")],
            hop="some_hop",
            log=LogMode.QUIET,
        )
        assert host._connections.has_tunnel

        host.hop = None
        host.rebuild_connections()
        assert not host._connections.has_tunnel


# ---------------------------------------------------------------------------
# Netcat hop guards and support
# ---------------------------------------------------------------------------


class TestNetcatGetThroughHop:
    @pytest.mark.asyncio
    async def test_nc_get_uses_forward_port_when_tunneled(self, tmp_path):
        """Netcat GET through a hop uses SSH port forwarding (reversed-listener approach)."""
        from pathlib import Path

        from otto.host.transfer import NcFileTransfer

        mock_connections = MagicMock(spec=ConnectionManager)
        mock_connections.has_tunnel = True
        mock_connections.ip = "10.0.0.1"
        mock_connections.term = "ssh"
        mock_connections._name = "test"
        mock_connections.forward_port = AsyncMock(return_value=44444)

        # exec_cmd handles every control + transfer command: file-size stat,
        # port-find, and the nc listener.
        async def mock_exec(cmd: str, *a, **kw) -> CommandResult:
            if cmd.startswith("stat"):
                # `stat -L -c '%s %F'`: size AND type, the link followed.
                output = "9 regular file\n"
            elif "nc " in cmd:
                output = ""
            else:  # port-find
                output = "55555\n"
            return _cs(command=cmd, output=output, status=Status.Success, retcode=0)

        mock_exec = AsyncMock(side_effect=mock_exec)

        ft = NcFileTransfer(
            connections=mock_connections,
            name="test",
            transfer="nc",
            nc_options=NcOptions(
                exec_name="nc",
                port=9000,
                port_strategy="python",
                port_cmd=None,
                listener_check="ss",
                listener_cmd=None,
            ),
            get_local_ip=lambda: "127.0.0.1",
            exec_cmd=mock_exec,
            userland=None,
        )

        with (
            patch.object(ft, "_wait_for_remote_listener", new_callable=AsyncMock),
            patch(
                "otto.host.transfer.nc._connect_with_retry", new_callable=AsyncMock
            ) as mock_connect,
        ):
            # Mock reader that returns file data then EOF.
            mock_reader = AsyncMock()
            mock_reader.read = AsyncMock(side_effect=[b"test data", b""])
            mock_writer = MagicMock()
            mock_writer.close = MagicMock()
            mock_writer.wait_closed = AsyncMock()
            mock_connect.return_value = (mock_reader, mock_writer)

            dst = tmp_path
            res = await ft.get_files(
                src_files=[Path("/remote/a.txt")], dest_dir=dst, show_progress=False
            )
            status, err = res.status, res.msg

            assert status == Status.Success, f"Unexpected error: {err}"
            # Verify port forwarding was used.
            mock_connections.forward_port.assert_awaited_once_with(dest_port=55555)
            # Verify connection went through the forwarded port.
            mock_connect.assert_awaited_once()
            call_args = mock_connect.call_args
            assert call_args[0][0] == "localhost"
            assert call_args[0][1] == 44444
            # Verify the downloaded file was written.
            assert (dst / "a.txt").read_bytes() == b"test data"

    @pytest.mark.asyncio
    async def test_nc_get_without_tunnel_uses_start_server(self, tmp_path):
        """Without a hop, netcat GET uses asyncio.start_server (remote connects back)."""
        from pathlib import Path

        from otto.host.transfer import NcFileTransfer

        mock_connections = MagicMock(spec=ConnectionManager)
        mock_connections.has_tunnel = False
        mock_connections.ip = "10.0.0.1"
        mock_connections.term = "ssh"
        mock_connections._name = "test"

        # exec_cmd handles the file-size stat and the `nc <ip> <port> < src` send
        # command. N-LESS since 2026-08-25: the sender no longer asks the device for
        # `-N`, and this arm's local end closes on the stat's byte count instead.
        async def mock_exec(cmd: str, *a, **kw) -> CommandResult:
            output = "9 regular file\n" if cmd.startswith("stat") else ""
            return _cs(command=cmd, output=output, status=Status.Success, retcode=0)

        mock_exec = AsyncMock(side_effect=mock_exec)

        ft = NcFileTransfer(
            connections=mock_connections,
            name="test",
            transfer="nc",
            nc_options=NcOptions(
                exec_name="nc",
                port=9000,
                port_strategy="python",
                port_cmd=None,
                listener_check="ss",
                listener_cmd=None,
            ),
            get_local_ip=lambda: "127.0.0.1",
            exec_cmd=mock_exec,
            userland=None,
        )

        with patch("asyncio.start_server", new_callable=AsyncMock) as mock_start_server:
            # Simulate the server accepting a connection that sends data.
            mock_socket = MagicMock()
            mock_socket.getsockname.return_value = ("0.0.0.0", 12345)
            mock_server = AsyncMock()
            mock_server.sockets = [mock_socket]
            mock_server.close = MagicMock()
            mock_server.wait_closed = AsyncMock()
            mock_start_server.return_value = mock_server

            # The exec_cmd for the N-less `nc` sender triggers the _on_connect callback.
            # We need to capture the callback and invoke it manually.
            async def fake_start_server(callback, host, port):
                # Simulate a connection by calling the callback.
                mock_reader = AsyncMock()
                mock_reader.read = AsyncMock(side_effect=[b"test data", b""])
                mock_writer = MagicMock()
                mock_writer.close = MagicMock()

                # Schedule the callback to run after start_server returns.
                async def _run_callback():
                    await callback(mock_reader, mock_writer)

                asyncio.get_running_loop().call_soon(lambda: asyncio.create_task(_run_callback()))
                return mock_server

            mock_start_server.side_effect = fake_start_server

            res = await ft.get_files(
                src_files=[Path("/remote/a.txt")], dest_dir=tmp_path, show_progress=False
            )
            status, err = res.status, res.msg

            assert status == Status.Success, f"Unexpected error: {err}"
            # Verify start_server was called (direct path), not forward_port.
            mock_start_server.assert_awaited_once()
            mock_connections.forward_port.assert_not_awaited()


class TestNetcatPutThroughHop:
    @pytest.mark.asyncio
    async def test_nc_put_uses_forward_port_when_tunneled(self):
        """Netcat PUT through a hop uses SSH port forwarding to reach the remote listener."""
        import tempfile
        from pathlib import Path

        from otto.host.transfer import NcFileTransfer

        mock_connections = MagicMock(spec=ConnectionManager)
        mock_connections.has_tunnel = True
        mock_connections.ip = "10.0.0.1"
        mock_connections.term = "ssh"
        mock_connections._name = "test"
        mock_connections.forward_port = AsyncMock(return_value=44444)

        # Simulate the remote nc command succeeding
        mock_exec = AsyncMock(
            side_effect=[
                # _find_free_port
                _cs(command="python3 ...", output="55555\n", status=Status.Success, retcode=0),
                # nc -l listen command
                _cs(command="nc -l ...", output="", status=Status.Success, retcode=0),
            ]
        )

        ft = NcFileTransfer(
            connections=mock_connections,
            name="test",
            transfer="nc",
            nc_options=NcOptions(
                exec_name="nc",
                port=9000,
                port_strategy="python",
                port_cmd=None,
                listener_check="ss",
                listener_cmd=None,
            ),
            get_local_ip=lambda: "127.0.0.1",
            exec_cmd=mock_exec,
            userland=None,
        )

        # Create a small temp file to transfer
        with tempfile.NamedTemporaryFile(delete=False, suffix=".txt") as tmp:
            tmp.write(b"test data")
            tmp_path = Path(tmp.name)

        try:
            with (
                patch.object(ft, "_wait_for_remote_listener", new_callable=AsyncMock),
                patch(
                    "otto.host.transfer.nc._connect_with_retry", new_callable=AsyncMock
                ) as mock_connect,
            ):
                mock_writer = MagicMock()
                mock_writer.write = MagicMock()
                mock_writer.drain = AsyncMock()
                mock_writer.close = MagicMock()
                mock_writer.wait_closed = AsyncMock()
                mock_connect.return_value = (MagicMock(), mock_writer)

                await ft.put_files(src_files=[tmp_path], dest_dir=Path("/tmp"), show_progress=False)

                # Verify port forwarding was used
                mock_connections.forward_port.assert_awaited_once_with(dest_port=55555)
                # Verify connection went to localhost via the forwarded port
                mock_connect.assert_awaited_once()
                call_args = mock_connect.call_args
                assert call_args[0][0] == "localhost"
                assert call_args[0][1] == 44444
        finally:
            tmp_path.unlink()

    @pytest.mark.asyncio
    async def test_nc_put_without_tunnel_connects_directly(self):
        """Without a hop, netcat PUT connects directly to the target IP."""
        import tempfile
        from pathlib import Path

        from otto.host.transfer import NcFileTransfer

        mock_connections = MagicMock(spec=ConnectionManager)
        mock_connections.has_tunnel = False
        mock_connections.ip = "10.0.0.1"
        mock_connections.term = "ssh"
        mock_connections._name = "test"

        # Command-dispatched, not a positional list: the listener check polls
        # and now COUNTS listeners, and a listener gone before we connect is
        # refused as another process's -- so the fake one waits for the connect.
        connected = asyncio.Event()

        async def mock_exec(cmd: str, **_kw) -> CommandResult:
            if "nc -l" in cmd:
                await connected.wait()
                return _cs(command=cmd, output="", status=Status.Success, retcode=0)
            if "grep -c" in cmd:
                return _cs(command=cmd, output="1", status=Status.Success, retcode=0)
            return _cs(command=cmd, output="55555\n", status=Status.Success, retcode=0)

        ft = NcFileTransfer(
            connections=mock_connections,
            name="test",
            transfer="nc",
            nc_options=NcOptions(
                exec_name="nc",
                port=9000,
                port_strategy="python",
                port_cmd=None,
                listener_check="ss",
                listener_cmd=None,
            ),
            get_local_ip=lambda: "127.0.0.1",
            exec_cmd=mock_exec,
            userland=None,
        )

        with tempfile.NamedTemporaryFile(delete=False, suffix=".txt") as tmp:
            tmp.write(b"test data")
            tmp_path = Path(tmp.name)

        try:
            with patch(
                "otto.host.transfer.nc._connect_with_retry", new_callable=AsyncMock
            ) as mock_connect:
                mock_writer = MagicMock()
                mock_writer.write = MagicMock()
                mock_writer.drain = AsyncMock()
                mock_writer.close = MagicMock()
                mock_writer.wait_closed = AsyncMock()

                async def fake_connect(*_a, **_kw):
                    connected.set()
                    return MagicMock(), mock_writer

                mock_connect.side_effect = fake_connect

                await ft.put_files(src_files=[tmp_path], dest_dir=Path("/tmp"), show_progress=False)

                # Verify direct connection (no forward_port called)
                mock_connections.forward_port.assert_not_awaited()
                call_args = mock_connect.call_args
                assert call_args[0][0] == "10.0.0.1"
                assert call_args[0][1] == 55555
        finally:
            tmp_path.unlink()


# ---------------------------------------------------------------------------
# Cycle detection
# ---------------------------------------------------------------------------


class TestCycleDetection:
    @pytest.mark.asyncio
    async def test_cycle_detection_in_tunnel_factory(self):
        """Verify that circular hop references are detected.

        Uses the transport built during __post_init__ (when _lab is None),
        then wires into a Lab — this is the production ordering and confirms
        _create_tunnel reads self._lab lazily rather than at build time.
        """
        from otto.labs.loader import Lab

        host_a = UnixHost(
            ip="10.0.0.1",
            element=Element(name="hostA"),
            creds=[Cred(login="user", password="pass")],
            hop="hostb",
            log=LogMode.QUIET,
        )
        host_b = UnixHost(
            ip="10.0.0.2",
            element=Element(name="hostB"),
            creds=[Cred(login="user", password="pass")],
            hop="hosta",
            log=LogMode.QUIET,
        )

        # Capture the transport built at construction time (with _lab=None).
        transport_a = host_a._connections._hop

        # Wire both hosts into a lab AFTER construction (production ordering).
        lab = Lab(name="cycle_test")
        lab.add_host(host_a)
        lab.add_host(host_b)

        # The transport was built before wiring; it must still detect the cycle.
        with pytest.raises(ValueError, match="Circular hop detected"):
            await transport_a.get_tunnel()

    @pytest.mark.asyncio
    async def test_hop_transport_reads_lab_lazily_after_addhost(self):
        """The transport built during __post_init__ (when _lab is None) must still
        resolve the hop once the host is added to a Lab — i.e. _create_tunnel reads
        self._lab lazily, not at build time.

        With the eager bug (lab = self._lab at build time), the closure holds
        None forever and get_tunnel() raises "no lab back-reference".
        With the lazy fix (lab = self._lab inside _create_tunnel), it resolves
        correctly after add_host wires self._lab.
        """
        from otto.labs.loader import Lab

        mock_ssh_conn = MagicMock(spec=SSHClientConnection)

        # Patch asyncssh.connect BEFORE construction so the closure captures the mock.
        # _build_hop_transport does `from asyncssh import connect as _ssh_connect`
        # at call time — patching asyncssh.connect makes the import pick up the mock.
        with patch("asyncssh.connect", AsyncMock(return_value=mock_ssh_conn)):
            jumpbox = UnixHost(
                ip="10.10.0.1",
                element=Element(name="jumpbox"),
                creds=[Cred(login="admin", password="secret")],
                log=LogMode.QUIET,
            )
            target = UnixHost(
                ip="10.10.0.2",
                element=Element(name="target"),
                creds=[Cred(login="user", password="pass")],
                hop="jumpbox",
                log=LogMode.QUIET,
            )

            # Capture the transport built at __post_init__ time — _lab was None then.
            transport = target._connections._hop
            assert transport is not None, "hop transport should be wired at construction"

            # Wire both hosts into a lab AFTER construction (production ordering).
            lab = Lab(name="lazy_test")
            lab.add_host(jumpbox)
            lab.add_host(target)

            # Drive the transport — must NOT raise "no lab back-reference" if lazy.
            result = await transport.get_tunnel()

        # If lazy read works, we resolved the hop and got back the mock SSH connection.
        assert result is mock_ssh_conn


# ---------------------------------------------------------------------------
# Standalone host: hop resolution via active OttoContext (FD-model)
# ---------------------------------------------------------------------------


class TestStandaloneHostHopResolution:
    @pytest.mark.asyncio
    async def test_standalone_host_resolves_hop_from_active_context_lab(self):
        """A host constructed standalone (not add_host'd) with a hop must resolve the
        hop target from the active OttoContext's lab (FD-model), not raise.

        Regression test for: _create_tunnel raising "no lab back-reference" when
        self._lab is None because the host was never added to a Lab.
        """
        from otto.context import OttoContext, reset_context, set_context
        from otto.labs.loader import Lab

        mock_ssh_conn = MagicMock(spec=SSHClientConnection)

        with patch("asyncssh.connect", AsyncMock(return_value=mock_ssh_conn)):
            # Build the hop TARGET and add it to a Lab.
            jumpbox = UnixHost(
                ip="10.20.0.1",
                element=Element(name="jumpbox"),
                creds=[Cred(login="admin", password="secret")],
                log=LogMode.QUIET,
            )
            lab = Lab(name="fd_model_test")
            lab.add_host(jumpbox)

            # Install the lab in an active OttoContext so try_get_context() returns it.
            ctx = OttoContext(lab=lab)
            token = set_context(ctx)
            try:
                # Build the host-under-test STANDALONE — do NOT add_host it.
                # Its _lab remains None; the hop target must come from the active context.
                standalone = UnixHost(
                    ip="10.20.0.2",
                    element=Element(name="target"),
                    creds=[Cred(login="user", password="pass")],
                    hop="jumpbox",
                    log=LogMode.QUIET,
                )
                assert standalone._lab is None, "standalone host must have no lab back-reference"

                transport = standalone._connections._hop
                assert transport is not None, "hop transport should be wired at construction"

                # Drive the tunnel — must NOT raise "no lab back-reference" or
                # "cannot resolve hop"; it should reach the mocked asyncssh.connect.
                result = await transport.get_tunnel()
            finally:
                reset_context(token)

        assert result is mock_ssh_conn, (
            "Standalone host should have resolved jumpbox from the active context's lab"
        )
