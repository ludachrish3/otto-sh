"""
Connection management for remote hosts.

ConnectionManager owns all raw transport connections (SSH, SFTP, FTP, Telnet)
for a single remote host. It provides lazy-connect coroutines that create the
connection on first call and reuse it thereafter.

When a ``HopTransport`` is provided (via the *hop* parameter), all
connections are routed through the hop's SSH tunnel:

- SSH connections use asyncssh's native ``tunnel`` parameter.
- Telnet connections use SSH local port forwarding to reach the target
  through the tunnel.
- SFTP piggybacks on the (already tunneled) SSH connection.
- FTP uses ``TunneledFtpClient``, which forwards the control port and
  dynamically forwards each PASV data port through the tunnel.
- Netcat transfers use ``forward_port`` to reach the remote ``nc``
  listener through the tunnel (both PUT and GET directions).

Every host builds its manager through the term registry
(``build_term_backend(term, ctx)``). To replace the real transport with a
test double, register a subclass under the term's name with
``register_term_backend(..., overwrite=True)`` — no monkeypatching of library
functions needed.
"""

import asyncio
import contextlib
import functools
import logging
import os
from collections.abc import AsyncGenerator, Callable, Generator
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, NoReturn

from pydantic import SecretStr
from typing_extensions import final, override

from ..cancel_safe import result_within
from ..errors import OttoError
from ..models.base import Cred
from ..registry import BackendRegistry, Ref, class_backend, registration_boundary
from .login_proxy import LoginProxyError, cred_for, default_login, resolve_chain
from .options import (
    DEFAULT_RELEASE_QUIET,
    ConsoleOptions,
    FtpOptions,
    SftpOptions,
    SshOptions,
    TelnetOptions,
)
from .telnet import (
    TelnetClient,
    open_connection_default,
    release_budget,
    single_client,
)
from .telnet import retries_failed_open as telnet_retries_failed_open
from .transport import (
    HopTransportTornDownError,
    abort_ssh_connection,
    hold_while_current,
    teardown_ssh_connection,
)

if TYPE_CHECKING:
    import aioftp
    from asyncssh import SFTPClient, SSHClientConnection

    from ..registry import BackendEntry, Proposed
    from .console import ConsoleClient
    from .transport import HopTransport

_FTP_QUIT_WAIT: float = 5.0
"""Seconds a close waits for the server's answer to ``QUIT`` before it closes the socket.

The answer is one line and carries nothing otto needs; a server that sends none
must not hold up the close, or a second close waiting behind it."""


@dataclass(frozen=True, slots=True)
class TelnetTarget:
    """Where a telnet client must dial to reach a device.

    Two fields that are easy to swap and impossible to tell apart once they
    are a bare pair — a hostname that is sometimes the device and sometimes
    ``"localhost"``, and a port that is sometimes the console's and sometimes
    an ephemeral local one. Naming them is what makes a caller's mistake
    visible at the call site rather than at connect time.
    """

    host: str
    """The address to dial -- the device's own ip, or ``"localhost"`` when tunnelled."""

    port: int
    """The port to dial -- ``telnet_options.port``, or the forwarded local port."""

    forwarded: bool = field(default=False, kw_only=True)
    """Whether this is a forward through an ssh hop. Never read off the address, because a device
    or a tunnel the user opened can be at a loopback address too."""


@dataclass(frozen=True, slots=True)
class ConsoleEndpoint:
    """The console server as the ``console`` term reaches it: its ip and the hop transport to use.

    Built by :meth:`otto.host.remote_host.RemoteHost.console_endpoint` from
    the SERVER's host record. With ``dial: ssh`` *hop* tunnels into the
    server itself; with ``dial: direct`` it is the server's own hop chain, or
    ``None`` when the server is directly reachable. The connection manager
    that holds it closes *hop* on ``close()``.
    """

    server_ip: str
    """The console server's ``ip`` -- dialled by ``dial: direct``."""

    hop: "HopTransport | None"
    """The transport to forward through, or ``None`` to dial *server_ip* directly."""


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class SessionEnds:
    """The two ends of a host's login session, as the host itself sees them.

    A term that can report them does so through
    :meth:`ConnectionManager.session_ends_command`. Behind NAT, a port forward
    or a hop, these differ from the lab's ``ip`` and port: they are where the
    session really arrives.
    """

    server_address: str
    """The host's own address that the session arrived on."""

    server_port: int
    """The host's port that the session arrived on."""

    client_address: str
    """The address the session came from, as the host sees it."""


SSH_CONNECTION_COMMAND = 'printf "%s\\n" "${SSH_CONNECTION-}"'
"""The command that prints ``SSH_CONNECTION`` in the session's own shell, or an empty line."""

_SESSION_ENDS_FIELDS = 4
"""``SSH_CONNECTION`` holds the client address, client port, server address and server port."""

_PORTS = range(1, 65536)


def parse_session_ends(output: str) -> SessionEnds | None:
    """Read the session's ends from *output* in the form of ``SSH_CONNECTION``.

    The form is four fields separated by whitespace: the client address, the
    client port, the server address and the server port. Anything else, an
    empty line included, gives ``None``. Both ports must be numbers from 1
    to 65535. Addresses are kept as written, so an IPv6 pair stays intact.
    """
    fields = output.split()
    if len(fields) != _SESSION_ENDS_FIELDS:
        return None
    client_address, client_port, server_address, server_port = fields
    if not (client_port.isdigit() and server_port.isdigit()):
        return None
    if int(client_port) not in _PORTS or int(server_port) not in _PORTS:
        return None
    return SessionEnds(
        server_address=server_address,
        server_port=int(server_port),
        client_address=client_address,
    )


@final
@dataclass(frozen=True)
class TermContext:
    """Construction inputs a host provides to build its connection backend.

    The frozen public seam for custom term backends; carries only what the built-in already
    receives at its call site (no new coupling). Unix and embedded hosts both build through
    ``build_term_backend(term, ctx)``. An embedded host leaves the ssh, sftp and ftp
    options ``None``, and forces ``login=False`` on its telnet and console options and
    ``single_client_console=True`` on telnet: an RTOS shell has no login step, and its one
    console serves one client.
    """

    ip: str
    creds: list[Cred]
    term: str
    name: str
    hop: "HopTransport | None" = None
    ssh_options: SshOptions | None = None
    telnet_options: TelnetOptions | None = None
    sftp_options: SftpOptions | None = None
    ftp_options: FtpOptions | None = None
    console_options: ConsoleOptions | None = None
    console_endpoint: "Callable[[], ConsoleEndpoint] | None" = None
    """Resolves where the ``console`` term dials; called lazily, on the first
    console dial, so no lab lookup happens at host construction."""
    host_id: str = field(kw_only=True)
    """The host's otto ID, the name its SSH host key is checked and recorded
    under (:attr:`name` is a display label and is never used for that)."""
    release_quiet: float = field(kw_only=True, default=DEFAULT_RELEASE_QUIET)
    """The host's ``release_quiet``, the silence that ends a single-client line's
    release, where otto cannot see that the device has finished."""


logger = logging.getLogger(__name__)

LOGINLESS = Cred(login="", password=SecretStr(""))
"""The auth a transport uses when no cred applies — today's ``('', '')`` as a ``Cred``."""


@contextlib.contextmanager
def teardown_step(name: str, step: str) -> "Generator[None, None, None]":
    """Guard one teardown step: log-and-continue, so cleanup can't mask real failures.

    Wraps a best-effort cleanup action — a close, a remote ``rm -rf`` — so its
    failure is a warning (``"{name}: {step} teardown failed: {e}"``), not the
    operation's outcome: if the body being cleaned up after already raised,
    the primary exception survives; if it succeeded, a failed cleanup doesn't
    fail it retroactively. This is the wrapper the
    ``no-awaited-exec-in-finally`` / ``no-awaited-close-in-finally``
    architecture gates point at; :func:`otto.lifecycle.compensate` is the
    alternative when the cleanup must also survive cancellation.

    Catches ``Exception`` only — ``CancelledError`` still propagates: an
    abandoned teardown (second Ctrl+C / deadline expiry) stops the chain
    loudly rather than pretending to finish it (chaos spec: teardown chain
    robustness).
    """
    try:
        yield
    except Exception as e:  # noqa: BLE001 — teardown chain must not let one step skip the rest
        logger.warning(f"{name}: {step} teardown failed: {e}")


_tunneled_ftp_client_cls: "type[aioftp.Client] | None" = None


def _build_tunneled_ftp_client_cls() -> "type[aioftp.Client]":
    """Build (once) the ``aioftp.Client`` subclass that routes FTP data connections through a hop.

    Defined lazily — and cached — so merely importing this module does not pull
    in the heavy ``aioftp`` package. ``aioftp`` is only needed when an FTP
    connection is actually opened (or the class is introspected by a test). See
    ``tests/unit/host/test_lazy_network_imports.py``. The cached class is also
    surfaced as the module attribute ``TunneledFtpClient`` via ``__getattr__``,
    so ``from otto.host.connections import TunneledFtpClient`` and
    ``isinstance(...)`` checks remain stable.
    """
    global _tunneled_ftp_client_cls  # noqa: PLW0603 — module-level singleton/cache
    if _tunneled_ftp_client_cls is not None:
        return _tunneled_ftp_client_cls

    import aioftp

    class TunneledFtpClient(aioftp.Client):
        """aioftp Client that routes FTP data connections through an SSH hop.

        FTP passive mode announces dynamic data ports via PASV responses.
        This subclass intercepts each *data* connection attempt and creates
        a corresponding SSH port forward so the data flows through the
        tunnel alongside the control connection.

        The control connection (port 21) is already forwarded by
        ``ConnectionManager`` before ``connect()`` is called, so the tunnel
        override is only activated after the control connection is established.
        """

        def __init__(  # type: ignore[no-untyped-def]
            self,
            hop: "HopTransport",
            dest_host: str,
            *,
            check_current: "Callable[[], None]" = lambda: None,
            **kwargs: Any,
        ) -> None:
            super().__init__(**kwargs)
            self._hop = hop
            self._dest_host = dest_host
            # Raises once the client's connections were torn down: the hop
            # itself is reusable, and would open a tunnel nobody closes.
            self._check_current = check_current
            self._tunnel_data = False

        @override
        async def connect(self, host: str, port: int = aioftp.DEFAULT_PORT) -> list[str]:  # type: ignore[override]
            # Control connection is already forwarded — connect normally.
            info = await super().connect(host, port)
            # Enable tunnel override for subsequent PASV data connections.
            self._tunnel_data = True
            return info

        @override
        async def _open_connection(  # type: ignore[no-untyped-def, override]
            self, host: str, port: int
        ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
            if not self._tunnel_data:
                return await super()._open_connection(host, port)
            # Open a direct SSH channel to the FTP server's data port instead of
            # opening a local listener and connecting through it. The listener
            # approach (via ``forward_local_port``) leaves both the listener and
            # the local-side accept socket in ``HopTransport._port_forwards``;
            # those linger until the hop closes, and the local socket pair
            # (127.0.0.1:X → 127.0.0.1:Y) hits asyncio's ``__del__`` after the
            # test ends, raising ``ResourceWarning`` which pytest's
            # ``[unraisable]`` plugin escalates into a flake on the *next* test.
            # ``conn.open_connection`` returns ``(SSHReader, SSHWriter)`` (duck-
            # compatible with asyncio's stream pair) tied directly to the SSH
            # channel — closes cleanly when aioftp closes the writer.
            self._check_current()
            conn = await self._hop.get_tunnel()
            return await conn.open_connection(self._dest_host, port)  # ty: ignore[invalid-explicit-return]

    _tunneled_ftp_client_cls = TunneledFtpClient
    return _tunneled_ftp_client_cls


def __getattr__(name: str) -> Any:
    # PEP 562: expose ``TunneledFtpClient`` as a module attribute without
    # importing aioftp at module load. Triggered by
    # ``from otto.host.connections import TunneledFtpClient`` and any
    # ``otto.host.connections.TunneledFtpClient`` access.
    if name == "TunneledFtpClient":
        return _build_tunneled_ftp_client_cls()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


_REDACTED_CONNECT_KEYS = frozenset({"password", "passphrase"})

SSH_DEBUG_ENV_VAR = "OTTO_SSH_DEBUG"
"""The env var that raises asyncssh's debug level for one invocation (1..3)."""

_SSH_DEBUG_LEVELS = range(1, 4)
"""asyncssh's own accepted debug levels: 1..3."""


_SSH_PACKET_DUMP_LEVEL = 3
"""The asyncssh debug level that dumps raw packets, passwords included."""


@functools.cache
def _warn_packet_dump() -> None:
    """Warn, once per process, that ``OTTO_SSH_DEBUG=3`` logs passwords in clear."""
    logger.warning(
        f"{SSH_DEBUG_ENV_VAR}=3 logs raw SSH packets: passwords and sudo/su answers "
        "appear in clear in the log; use it only on a test host and delete the log after"
    )


def _parse_ssh_debug_level(raw: str) -> int | None:
    """Parse *raw* as an asyncssh debug level, or ``None`` if it is not one of 1..3."""
    try:
        level = int(raw)
    except ValueError:
        return None
    return level if level in _SSH_DEBUG_LEVELS else None


def apply_ssh_debug_level() -> None:
    """Raise asyncssh's own logger level from ``OTTO_SSH_DEBUG`` (1..3).

    Raising asyncssh's internal debug level alone is not enough for a user to
    SEE level 2's "Key exchange alg" line: otto pins the ``asyncssh`` library
    logger at WARNING by default (``logger.management.DEFAULT_LIBRARY_LEVELS``),
    which drops every DEBUG record asyncssh emits before it reaches a handler.
    So a valid value also lifts otto's own ``asyncssh`` logger floor to DEBUG
    via :func:`otto.logger.management.apply_library_levels`, which remembers
    the override on its state — a later ``install_console`` re-applies it
    rather than reverting to the WARNING default. This runs on every connect
    (inside :func:`ssh_connect`), which is AFTER the CLI applies a project's
    ``[logging.levels]`` once at startup, so from the first connect on a
    valid ``OTTO_SSH_DEBUG`` overrides a project's ``asyncssh`` entry for the
    rest of the process — by design: an explicit per-invocation opt-in to a
    trace beats a standing noise-floor entry. Unset ``OTTO_SSH_DEBUG`` to get
    the project's floor back. A value outside 1..3 is reported and ignored
    rather than turned into a ValueError on every connect, and lifts nothing.

    Level 3 is asyncssh's raw packet dump: the password-auth request and every
    channel byte (a sudo or su answer included) reach the log in clear. It is
    kept as an explicit debug tool, and its first use in a process logs one
    WARNING saying so.
    """
    raw = os.environ.get(SSH_DEBUG_ENV_VAR)
    if raw is None:
        return
    level = _parse_ssh_debug_level(raw)
    if level is None:
        logger.warning(
            f"{SSH_DEBUG_ENV_VAR}={raw!r} is not an asyncssh debug level (1..3); ignored"
        )
        return
    from ._asyncssh import asyncssh

    asyncssh.set_debug_level(level)
    if level == _SSH_PACKET_DUMP_LEVEL:
        _warn_packet_dump()

    from ..logger import management

    management.apply_library_levels({"asyncssh": "DEBUG"})


def describe_connect_kwargs(name: str, host: str, kwargs: dict[str, Any]) -> str:
    """One DEBUG line showing exactly what leaves otto for ``asyncssh.connect``.

    Secrets are replaced by ``'***'`` when present; an absent password is
    shown as ``None`` because a login-less connect is worth seeing. Only
    ``password`` (passed beside *kwargs*) and ``passphrase`` (in *kwargs*,
    from ``SshOptions.passphrase``) are redacted; both arrive as
    ``SecretStr``, and ``extra`` can name neither. otto's curated
    ``client_keys`` field carries paths, but key DATA handed in through
    ``extra`` would be printed verbatim at DEBUG.
    """
    shown = {
        k: ("***" if k in _REDACTED_CONNECT_KEYS and v is not None else v)
        for k, v in kwargs.items()
    }
    return f"{name}: asyncssh.connect({host!r}) kwargs={shown!r}"


def describe_negotiated(name: str, conn: Any) -> str:
    """One DEBUG line with what the handshake agreed to, from ``get_extra_info``.

    asyncssh exposes the ciphers, MACs, compression and the peer's version
    banner; it does not expose the key-exchange algorithm after the exchange,
    which is what ``OTTO_SSH_DEBUG=2`` is for.
    """
    info = conn.get_extra_info
    return (
        f"{name}: negotiated server={info('server_version')!r} "
        f"cipher={info('send_cipher')}/{info('recv_cipher')} "
        f"mac={info('send_mac')}/{info('recv_mac')} "
        f"compression={info('send_compression')}/{info('recv_compression')}"
    )


async def ssh_connect(
    host: str,
    *,
    password: SecretStr | None,
    passphrase: SecretStr | None = None,
    **kwargs: Any,
) -> Any:
    """Lazy, patchable wrapper around :func:`asyncssh.connect`.

    Kept as a module-level seam (tests monkeypatch it) while deferring the heavy
    ``asyncssh`` import to connect-time — see
    ``tests/unit/host/test_lazy_network_imports.py``. Every connect otto makes
    comes through here, including the hop tunnels, which is what makes it the
    right place for the two pieces of process-wide asyncssh state otto sets:
    the cryptography deprecation filters (put back at the front of
    ``warnings.filters``, as the FFDH one fires during the handshake; see
    ``otto.host._asyncssh.install_asyncssh_warning_filters``) and the
    ``OTTO_SSH_DEBUG`` level.

    *password* and *passphrase* (``SshOptions.passphrase``, the key
    passphrase) stay ``SecretStr`` here and are unwrapped inside the
    ``connect(...)`` call itself, so no otto frame on a failing connect's
    traceback holds a raw value (see :mod:`otto.host.secret_wire`).
    """
    from ._asyncssh import asyncssh, install_asyncssh_warning_filters

    install_asyncssh_warning_filters()
    apply_ssh_debug_level()

    return await asyncssh.connect(
        host,
        password=password.get_secret_value() if password is not None else None,
        passphrase=passphrase.get_secret_value() if passphrase is not None else None,
        **kwargs,
    )


async def connect_and_describe(
    name: str,
    host: str,
    kwargs: dict[str, Any],
    options: SshOptions,
    *,
    password: SecretStr | None,
    alias: str,
    apply_post_connect: bool = True,
    on_open: "Callable[[SSHClientConnection], None] | None" = None,
    check_current: "Callable[[], None]" = lambda: None,
) -> "SSHClientConnection":
    """Open one SSH connection through the seam and say what happened.

    Logs the redacted kwargs before the connect and the negotiated
    server/cipher/MAC/compression tuple after it, with *options*' post-connect
    hook run in between — so every connect otto makes (target, per-user, hop)
    answers "were my options respected" in the same two DEBUG lines.

    *password* is passed apart from *kwargs*, which never carry one
    (``SshOptions.extra`` cannot name it), and stays a ``SecretStr`` down to
    :func:`ssh_connect`, which unwraps it inside the library call.

    *kwargs* are the call site's own (the login and the hop tunnel);
    *options*' kwargs for host *alias* are added after them here
    (``SshOptions._kwargs``), so the host ID the key
    is checked under and the one a refusal names come from this one argument.
    *alias* is the host's otto ID (the hop's, for a hop tunnel), never its
    display name.

    A connection refused over its host key raises
    :class:`~otto.host.errors.HostKeyRefusedError`, whatever layer refused it
    (:func:`~otto.host.host_key_client.host_key_refusal` judges); asyncssh has
    already aborted it by then, before any credential was sent, so there is
    no connection here to tear down. A host that offers only SHA-1 host keys
    fails with asyncssh's own error, the setting that accepts them added
    (:func:`~otto.host.host_key_client.sha1_only_failure`).

    *apply_post_connect* is ``False`` for a hop tunnel connection: a tunnel is
    a transport to the hop, not a session on it, so the hop host's structured
    forwards and ``post_connect`` hook belong to the hop's own session and
    must not run once per hopped target — see ``RemoteHost._build_hop_transport``.

    *on_open*, when given, is called with the connection the moment its
    transport to *host* is open (the TCP connect, or the hop's channel),
    before the server has said anything, and whether or not the handshake
    then finishes: :meth:`ConnectionManager.ssh` reads from it how far a
    failed connect got (``_WatchedClientFactory``).

    *check_current* raises once the connection is no longer wanted; it is
    called before each post-connect step.
    """
    kwargs = {**kwargs, **options._kwargs(alias=alias)}  # noqa: SLF001 — intra-package access to SshOptions._kwargs
    logger.debug(describe_connect_kwargs(name, host, {**kwargs, "password": password}))
    if on_open is not None:
        kwargs["client_factory"] = _WatchedClientFactory(kwargs.get("client_factory"), on_open)
    # The check _kwargs built (None with checking off): the refusal is judged
    # against the same host, port and file the connection checked.
    check = kwargs["known_hosts"]
    try:
        conn = await ssh_connect(host, password=password, **kwargs)
    except Exception as exc:
        # Lazy: the judges import asyncssh, loaded by now on this path.
        from .host_key_client import host_key_refusal, sha1_only_failure

        explained = host_key_refusal(exc, check, address=host) if check is not None else None
        explained = explained or sha1_only_failure(exc, alias=alias)
        if explained is not None:
            raise explained from exc
        raise
    try:
        if apply_post_connect:
            await options._apply_post_connect(conn, check_current=check_current)  # noqa: SLF001 — intra-package access to SshOptions._apply_post_connect
        logger.debug(describe_negotiated(name, conn))
    except BaseException:
        # Nobody else has seen the connection yet, so nobody else can close it.
        abort_ssh_connection(conn)
        raise
    return conn


@dataclass(frozen=True)
class _WatchedClientFactory:
    """asyncssh's ``client_factory``, wrapped so *on_open* sees each connection as it opens.

    asyncssh builds the client object once the transport is open and calls
    its ``connection_made`` with the connection, before any byte is read.
    *factory* is otto's host-key client factory, or ``None`` with checking
    off (asyncssh's plain ``SSHClient``); the client it builds is otherwise
    untouched. A value, equal when the factories it wraps are equal: the
    observer changes nothing about the client.
    """

    factory: "Callable[[], Any] | None"
    on_open: "Callable[[SSHClientConnection], None]" = field(compare=False)

    def __call__(self) -> Any:
        """Build the connection's client object, its ``connection_made`` reporting to *on_open*."""
        if self.factory is None:
            from ._asyncssh import asyncssh  # loaded by now: this runs inside a connect

            client = asyncssh.SSHClient()
        else:
            client = self.factory()
        made = client.connection_made
        on_open = self.on_open

        def connection_made(conn: "SSHClientConnection") -> None:
            on_open(conn)
            made(conn)

        client.connection_made = connection_made
        return client


@dataclass(frozen=True)
class _OpenSeen:
    """What one failed open of a host's own transport saw of the host, as two facts."""

    opened: bool
    """The transport to the host opened: a TCP connection to it, or an ssh
    channel to it through a jump (confirmed only once the jump has reached
    it). Never a proxy command's pipe, which opens before the proxy has
    reached anything, nor a hop's local forward, which accepts before its
    channel to the host exists."""

    answered: bool
    """The host's server spoke: its ssh version banner arrived, or its telnet
    server sent a byte."""


_NOTHING_SEEN = _OpenSeen(opened=False, answered=False)


def _open_may_be_up(*, started: bool, seen: _OpenSeen, cut: bool) -> bool:
    """Whether a failed open of a host's transport leaves the host possibly up (#1220).

    The one rule ``reboot``'s down phase reads a failed probe by
    (:attr:`ConnectionManager._may_be_up`); a failed open it does not spare
    shows the host down. Spared:

    - an open that failed before the host's own open *started*: the jump's
      tunnel (its connect, its login, a forward through it) failed or was
      cut, so the probe learned nothing about the host;
    - an open the host's server *answered* (:attr:`_OpenSeen.answered`),
      however it then failed: the host is running;
    - an open whose transport to the host had *opened*
      (:attr:`_OpenSeen.opened`) when a timeout *cut* it: the host accepted
      the connection and is slow.

    Down: the connect was refused or unreachable, the connect or the jump's
    channel to the host timed out or was refused, or the connection was
    reset or closed before the server said anything.
    """
    return not started or seen.answered or (seen.opened and cut)


def _is_cut(exc: BaseException) -> bool:
    """Whether *exc* is an open cut by a timeout: a probe's bound, or the library's own."""
    return isinstance(exc, (asyncio.CancelledError, TimeoutError, asyncio.TimeoutError))


@dataclass
class _SshOpenWatch:
    """One target ssh connect's connection, held from its transport opening to the connect's end.

    The connection's options hold the raw password, so :meth:`seen` drops it
    on every path out of the connect, success included, and nothing else
    keeps it.
    """

    conn: "SSHClientConnection | None" = None
    over_socket: bool = False
    """Whether the transport that opened is a socket: a TCP connection, or a
    jump's channel, which carries the jump's socket. A proxy command's pipe
    is not. Read when the transport opens: asyncssh forgets the transport
    once the connection is aborted."""

    def opened(self, conn: "SSHClientConnection") -> None:
        """Keep the connection to read once the connect ends (the connect's ``on_open``)."""
        self.conn = conn
        self.over_socket = conn.get_extra_info("socket") is not None

    def seen(self) -> _OpenSeen:
        """Return what the connect saw of the host, and drop the connection.

        The server answered when its version banner arrived; asyncssh keeps
        the banner in the connection's extra info after the connection is
        aborted.
        """
        conn, self.conn = self.conn, None
        if conn is None:
            return _NOTHING_SEEN
        return _OpenSeen(
            opened=self.over_socket,
            answered=conn.get_extra_info("server_version") is not None,
        )


def _seconds(value: Any) -> float:
    """Return a transport timeout as seconds; ``0`` for an unset or unreadable one.

    The curated fields are numbers; a telnet ``extra`` value (which
    telnetlib3 reads as a number) can be anything a lab file put there, and
    budget sizing must not raise on a value the transport itself would refuse.
    """
    if value is None or isinstance(value, bool):
        return 0.0
    if isinstance(value, int | float):
        return float(value)
    return 0.0


def _telnetlib3_waits(open_kwargs: dict[str, Any]) -> float:
    """Seconds ``telnetlib3.open_connection(**open_kwargs)`` can wait.

    The TCP connect (``connect_timeout``, unbounded when unset), then option
    negotiation (``connect_maxwait``, telnetlib3's default when not passed).
    """
    if "connect_maxwait" in open_kwargs:
        maxwait = _seconds(open_kwargs["connect_maxwait"])
    else:
        maxwait = open_connection_default("connect_maxwait")
    return _seconds(open_kwargs.get("connect_timeout")) + maxwait


def _console_logout_allowance(options: ConsoleOptions, *, owed: bool) -> float:
    """Seconds a console client's logout can spend; ``0`` when its close owes none (*owed*).

    Two ``login_timeout`` reads and a settle between them: a logout right
    after the login waits for the shell's first bytes, settles, types EOF and
    waits for the login prompt (see ``ConsoleClient.logout``).
    """
    if not owed:
        return 0.0
    return 2 * options.login_timeout + options.settle


class ConnectionManager:
    """Owns all raw transport connections for a single remote host.

    Connections are created lazily and reused across calls. Call ``close()``
    to release all open connections.

    When a ``HopTransport`` is provided (via the *hop* parameter), an SSH
    tunnel to the hop host is established lazily on first use. All protocol
    connections are then routed through this tunnel rather than connecting
    directly to the target IP.

    Subclass and register under a term's name to swap in test doubles without
    monkeypatching library functions::

        class FakeConnections(ConnectionManager):
            def __init__(self, **kwargs):
                super().__init__(**kwargs)  # no I/O: every slot starts empty
                self._ssh_conn = AsyncMock(spec=SSHClientConnection)

            async def ssh(self):
                return self._ssh_conn


        register_term_backend(
            "ssh",
            FakeConnections,
            host_families=frozenset({"unix"}),
            authenticates=True,
            overwrite=True,
        )
        host = UnixHost(..., term="ssh")

    The built-in :meth:`create` passes every :class:`TermContext` field as a
    keyword, so a double's ``__init__`` takes ``**kwargs`` and hands them to
    ``super().__init__``, which opens nothing; a double that sets its slots
    by hand instead misses whatever field ``close()`` or a rebuild's
    ``abandon()`` reads next. Overwriting a
    built-in is process-wide, so put the original back when the double is
    done: register ``ConnectionManager`` under the same name again, with the
    built-in's declarations and ``overwrite=True``. otto's own suite restores
    every registry after each test.
    """

    _may_be_up: bool = False
    """Whether the opens on this manager leave the host possibly up (#1220).

    Set by :meth:`ssh` and :meth:`telnet` when an open succeeds, or fails in
    a way :func:`_open_may_be_up` spares, and never cleared. A fresh probe
    reads it from its throwaway manager (``RemoteHost._probe_fresh``): a
    probe that failed while this is ``False`` shows the host down. The
    console term never sets it: a console server answers whatever the device
    behind it is doing, and a console's up phase needs a login prompt, so an
    old boot cannot pass it. A class default, so a test double that skips
    ``__init__`` reads ``False``.
    """

    _failed_at_jump: bool = False
    """Whether an open on this manager failed at the jump, before the host's own open began.

    Set with :attr:`_may_be_up`, from the same facts (:meth:`_note_failed_open`).
    ``reboot`` names the jump when every poll of its down phase failed there.
    """

    _generation: int = 0
    """Ended by every teardown, as ``_SshHopTransport``'s own is: see :meth:`_check_generation`.

    A class default, as :attr:`_may_be_up` is: a session open reads it on a
    double that skips ``__init__`` too.
    """

    _closes_under_way: int = 0
    """How many :meth:`close` calls have not returned: see :meth:`_admit`."""

    def __init__(  # noqa: PLR0913 — one options slot per transport plus the console endpoint seam; TermContext is the grouped form callers use via create()
        self,
        *,
        ip: str,
        creds: list[Cred],
        term: str,
        name: str,
        hop: "HopTransport | None" = None,
        ssh_options: SshOptions | None = None,
        telnet_options: TelnetOptions | None = None,
        sftp_options: SftpOptions | None = None,
        ftp_options: FtpOptions | None = None,
        console_options: ConsoleOptions | None = None,
        console_endpoint: "Callable[[], ConsoleEndpoint] | None" = None,
        host_id: str,
        release_quiet: float = DEFAULT_RELEASE_QUIET,
    ) -> None:
        self._release_quiet = release_quiet
        self._ip = ip
        self._host_id = host_id
        self._creds = creds
        self._term = term
        self._name = name
        self._hop = hop
        self._ssh_options = ssh_options or SshOptions()
        self._telnet_options = telnet_options or TelnetOptions()
        self._sftp_options = sftp_options or SftpOptions()
        self._ftp_options = ftp_options or FtpOptions()
        self._console_options = console_options or ConsoleOptions()
        self._console_endpoint_factory = console_endpoint
        self._console_endpoint: ConsoleEndpoint | None = None

        self._ssh_conn: "SSHClientConnection | None" = None
        self._sftp_conn: "SFTPClient | None" = None
        self._ftp_conn: "aioftp.Client | None" = None
        self._close_lock = asyncio.Lock()
        self._telnet_conn: TelnetClient | None = None
        self._console_conn: "ConsoleClient | None" = None
        self._unanswered = False

        # Per-user connections (spec 2026-09-01 §3): ``ssh_as``/``sftp_as``
        # authenticate the transport AS a given login, keyed by that login,
        # separate from the primary ``login_target`` slots above.
        self._user_ssh_conns: "dict[str, SSHClientConnection]" = {}
        self._user_sftp_conns: "dict[str, SFTPClient]" = {}
        self._user_locks: "dict[str, asyncio.Lock]" = {}

        # Concurrent callers of ``ssh()``/``telnet()``/``ftp()``/``sftp()``
        # would otherwise all see ``_*_conn is None``, all open their own
        # real connection, and race to assign the cache slot — leaving the
        # losers orphaned (no ``close()`` ever called on their transports,
        # ``ResourceWarning`` on GC). Same double-checked-locking shape as
        # ``SessionManager._ensure_session``.
        self._ssh_lock = asyncio.Lock()
        self._sftp_lock = asyncio.Lock()
        self._ftp_lock = asyncio.Lock()
        self._telnet_lock = asyncio.Lock()
        self._console_lock = asyncio.Lock()

    @classmethod
    def create(cls, ctx: "TermContext") -> "ConnectionManager":
        """Build a connection backend from a :class:`TermContext`.

        The uniform construction seam (WS#4): a host calls
        ``build_term_backend(name, ctx)``, which calls this, for built-in and
        custom backends alike. The built-in's ``create`` runs today's exact
        construction — internals untouched, only the call site moves here.
        """
        return cls(
            ip=ctx.ip,
            creds=ctx.creds,
            term=ctx.term,
            name=ctx.name,
            hop=ctx.hop,
            ssh_options=ctx.ssh_options,
            telnet_options=ctx.telnet_options,
            sftp_options=ctx.sftp_options,
            ftp_options=ctx.ftp_options,
            console_options=ctx.console_options,
            console_endpoint=ctx.console_endpoint,
            host_id=ctx.host_id,
            release_quiet=ctx.release_quiet,
        )

    @property
    def telnet_options(self) -> TelnetOptions:
        """Expose the stored ``TelnetOptions`` so custom callers honor the same configuration."""
        return self._telnet_options

    @property
    def console_options(self) -> ConsoleOptions:
        """The stored ``ConsoleOptions`` (server, port, dial, prompts)."""
        return self._console_options

    def login_target_for(self, *, protocol: str) -> str:
        """Return the login *protocol* authenticates as (spec 2026-09-13 cred-scope §3.2).

        First entry that applies, else ``""``.
        """
        return default_login(self._creds, protocol)

    @property
    def login_target(self) -> str:
        """The login the session should end up as — the active term's pick."""
        return self.login_target_for(protocol=self._term)

    def transport_cred_for(self, *, protocol: str) -> Cred | None:
        """Resolve the TRANSPORT cred for *protocol* — the pick's directly-loginable end.

        The pick's via-chain resolves to the cred with no proxy; a protocol
        with a shell replays the hops post-handshake, ftp uses the direct end
        as-is. ``None`` when no cred applies to *protocol* (no creds, or only
        creds scoped elsewhere) — callers substitute :data:`LOGINLESS`.
        """
        target = self.login_target_for(protocol=protocol)
        if not target:
            return None
        direct, _ = resolve_chain(self._creds, target_login=target, protocol=protocol)
        return direct

    @property
    # DEBT(no-tuple-return): a (user, password) pair; wants a frozen dataclass.
    # ast-grep-ignore: no-tuple-return
    def credentials(self) -> tuple[str, SecretStr | None]:
        """(username, password) for the active term's TRANSPORT auth.

        For a proxied ``login_target`` this is the via-chain's directly
        loginable end; the hops are applied post-handshake (see
        ``proxy_hops``). :data:`LOGINLESS`'s empty pair when no cred applies
        to the term.
        """
        cred = self.transport_cred_for(protocol=self._term) or LOGINLESS
        return (cred.login, cred.password)

    @property
    def proxy_hops(self) -> list[Cred]:
        """Proxied creds to apply after the marker handshake, outermost first.

        ``[]`` when no cred applies to the term — there is no chain to replay.
        """
        target = self.login_target
        if not target:
            return []
        _, hops = resolve_chain(self._creds, target_login=target, protocol=self._term)
        return hops

    @property
    def ip(self) -> str:
        """IP address this connection manager dials."""
        return self._ip

    @property
    def term(self) -> str:
        """Active terminal type (``'ssh'`` or ``'telnet'``)."""
        return self._term

    @term.setter
    def term(self, value: str) -> None:
        self._term = value

    def session_ends_command(self) -> str | None:
        """Return the command that prints this session's two ends, or ``None`` when the term cannot.

        The command runs in the session's own shell, never elevated, and
        prints one line that :func:`parse_session_ends` reads. Only the ssh
        term has one: it prints ``SSH_CONNECTION``. Every other term, a custom
        one registered with :func:`register_term_backend` included, returns
        ``None`` unless its class overrides this method.
        """
        return SSH_CONNECTION_COMMAND if self._term == "ssh" else None

    def connect_allowance(self, *, term: str | None = None) -> float:
        """Seconds one session open on *term* waits, bounded, besides the readiness deadline.

        *term* defaults to the active one; a caller sizing a login over another
        term of the same host (the survey's copies) names it. What a caller
        bounding a session open must allow per attempt on top of the shell's
        readiness deadline, read from the kwargs the transport is opened with
        (so an ``extra`` override counts as it applies):

        - ``ssh``: asyncssh's ``connect_timeout``, when set (it covers the TCP
          connect, key exchange and authentication). Unset, authentication is
          left to asyncssh's own ``login_timeout`` (120 s), which is not
          counted.
        - ``telnet``: telnetlib3's ``connect_timeout``, when set, and its option
          negotiation (``connect_maxwait``), plus the ``DONT ECHO`` negotiation
          (``echo_negotiation_timeout``).
        - ``console``: the same telnetlib3 waits (its ``connect_timeout``
          defaults to ``login_timeout``), the ECHO negotiation and the settle
          window. A console that logs in adds one ``login_timeout`` each for
          the login and password prompts, then, after a failed handshake, the
          longer of the two ways out: two reads that find the login refused,
          or one read and the close's logout (a read, a settle and another
          read, when ``logout`` is on).

        A wait otto leaves unbounded (an unset ``connect_timeout``, a telnet
        login prompt that never comes) adds nothing, so a caller still needs a
        margin of its own. Any other term counts ``0``.
        """
        term = self._term if term is None else term
        if term == "ssh":
            return _seconds(self._ssh_options.connect_timeout)
        if term == "telnet":
            telnet = self._telnet_options
            return _telnetlib3_waits(telnet._open_kwargs()) + telnet.echo_negotiation_timeout  # noqa: SLF001 — intra-package access to TelnetOptions._open_kwargs
        if term == "console":
            console = self._console_options
            dial = _telnetlib3_waits(console._open_kwargs())  # noqa: SLF001 — intra-package access to ConsoleOptions._open_kwargs
            opened = dial + console.echo_negotiation_timeout + console.settle
            if not console.login:
                return opened
            each = console.login_timeout
            owed = not self.keeps_console_shell(term=term)
            way_out = max(2 * each, each + _console_logout_allowance(console, owed=owed))
            return opened + 2 * each + way_out
        return 0.0

    def release_allowance(self, *, term: str | None = None) -> float:
        """Seconds one release of the stream on *term* can spend draining it, bounded.

        *term* defaults to the active one. A single-client stream is drained
        to quiet before it is closed, bounded by
        :func:`~otto.host.telnet.release_budget`, and a failed open
        releases its stream, so a caller bounding a session open allows this
        per attempt too. Whether a term's stream is single-client is
        :func:`~otto.host.telnet.single_client`, the decision the client's
        release itself makes; any other stream counts ``0``. A console's
        logout before its release is not counted here:
        :meth:`connect_allowance` counts it for a session open, and
        :meth:`close_allowance` for a close.
        """
        term = self._term if term is None else term
        if not single_client(term, self._telnet_options):
            return 0.0
        return release_budget(self._release_quiet)

    def close_allowance(self) -> float:
        """Seconds a close of these connections can spend on the active term's line, bounded.

        A console's logout and then the release (:meth:`release_allowance`).
        An open console answers for itself whether it owes the logout: a setup
        hook can log in on one whose options ask for no login.
        A caller that bounds :meth:`close` allows this on top of its margin
        for the transport's own teardown.
        """
        if self._term != "console":
            return self.release_allowance()
        client = self._console_conn
        owed = not self.keeps_console_shell() if client is None else client.owes_logout
        logout = _console_logout_allowance(self._console_options, owed=owed)
        return logout + self.release_allowance()

    def retries_failed_open(self, *, term: str | None = None) -> bool:
        """Return whether ``SessionManager._open_confirmed`` retries a failed open on *term*.

        That one sequence opens the default, named and pooled sessions alike;
        the rule is :func:`~otto.host.telnet.retries_failed_open`, the one
        the built session starts its own verdict from. This answers for the
        default session: a named or pooled open on a line that serves one
        client is not retried (the rule's *named*).
        """
        term = self._term if term is None else term
        return telnet_retries_failed_open(
            term, self._console_options, telnet_options=self._telnet_options
        )

    def keeps_console_shell(self, *, term: str | None = None) -> bool:
        """Return whether a session on *term* may leave its console shell to the next user.

        *term* defaults to the active one. True on a console whose options
        skip the login or the logout: its close then does not end the shell
        it found or started. The options' answer, for whoever sizes a wait before
        any console client exists: :meth:`connect_allowance`, :meth:`close_allowance`
        and :meth:`~otto.host.session.SessionManager.open_budget`. It is an upper bound of the
        client's own answer, ``not``
        :attr:`~otto.host.console.ConsoleClient.owes_logout`, from the same
        rule (:func:`~otto.host.console.console_owes_logout`) given the login
        the options ask for: a session-setup
        hook on a raw landing that logs in (``login: false``,
        ``console_login()``) leaves a client that owes a logout, and is
        counted here as keeping the shell.
        """
        term = self._term if term is None else term
        if term != "console":
            return False
        from .console import console_owes_logout  # off the CLI startup import graph on purpose

        return not console_owes_logout(self._console_options, logged_in=self._console_options.login)

    @property
    def connected(self) -> bool:
        """Whether any raw connection is currently open."""
        return bool(
            self._ssh_conn
            or self._telnet_conn
            or self._console_conn
            or self._sftp_conn
            or self._ftp_conn
            or self._user_ssh_conns
            or self._user_sftp_conns
        )

    @property
    def has_tunnel(self) -> bool:
        """Whether this connection manager is configured to use a tunnel."""
        return self._hop is not None

    async def open_tunnel(self) -> None:
        """Open the hop's tunnel now, when this manager has one; nothing otherwise.

        A caller that classifies a failure to log in to the TARGET opens the
        hop first: a hop's own refusal then raises here, as the hop's, and
        is never read as the target refusing the login.
        """
        if self._hop is not None:
            await self._ensure_tunnel()

    async def _ensure_tunnel(self) -> "SSHClientConnection":
        """Return the tunnel SSH connection, creating it via the hop transport if needed."""
        assert self._hop is not None  # noqa: S101 — internal invariant: callers must check has_tunnel before calling _ensure_tunnel()
        logger.debug(f"Establishing SSH tunnel for {self._name}")
        tunnel = await self._hop.get_tunnel()
        logger.debug(f"SSH tunnel established for {self._name}")
        return tunnel

    async def _forward_port(self, dest_port: int) -> int:
        """Forward a local ephemeral port to ``self._ip:dest_port`` through the tunnel.

        Returns the local port number to connect to.
        """
        assert self._hop is not None  # noqa: S101 — internal invariant: callers must check has_tunnel before calling _forward_port()
        self._admit()
        local_port = await self._hop.forward_port(self._ip, dest_port=dest_port)
        logger.debug(
            f"Forwarding localhost:{local_port} -> {self._ip}:{dest_port} for {self._name}"
        )
        return local_port

    def _note_failed_open(self, *, started: bool, seen: _OpenSeen, cut: bool) -> None:
        """Record what one failed open of the host's transport shows (#1220).

        *started* is whether the host's own open began (the jump's tunnel was
        up); *seen* and *cut* are what it saw and how it ended. Both flags
        come from these facts, here only.
        """
        may_be_up = _open_may_be_up(started=started, seen=seen, cut=cut)
        self._may_be_up = self._may_be_up or may_be_up
        self._failed_at_jump = self._failed_at_jump or not started

    async def ssh(self) -> "SSHClientConnection":
        """Return the live SSH connection, opening it if needed.

        This and every other method here that opens a connection raises
        :class:`~otto.host.transport.HopTransportTornDownError` when it is
        called while a :meth:`close` is under way, and when a :meth:`close` or
        :meth:`abandon` overtakes an open that would have succeeded. An
        overtaken open that fails raises its own failure.
        """
        if self._ssh_conn is not None:
            return self._ssh_conn
        async with self._opening(self._ssh_lock) as check_current:
            if self._ssh_conn is not None:
                return self._ssh_conn
            cred = self.transport_cred_for(protocol="ssh") or LOGINLESS
            logger.debug(f"Connecting to {self._name} via SSH")
            watch = _SshOpenWatch()
            started = False
            try:
                tunnel = None
                if self._hop is not None:
                    tunnel = await self._ensure_tunnel()
                started = True
                kwargs: dict[str, Any] = {"username": cred.login, "tunnel": tunnel}
                conn = await connect_and_describe(
                    self._name,
                    self._ip,
                    kwargs,
                    self._ssh_options,
                    password=cred.password,
                    alias=self._host_id,
                    on_open=watch.opened,
                    check_current=check_current,
                )
            except BaseException as exc:
                self._note_failed_open(started=started, seen=watch.seen(), cut=_is_cut(exc))
                raise
            watch.seen()  # drops the connection the watch held
            self._may_be_up = True
            await self._attach(_Detached.only(ssh=conn), check_current=check_current)
            logger.debug(f"Connected to {self._name} via SSH")
            return conn

    async def sftp(self) -> "SFTPClient":
        """Return the live SFTP client, opening it (and SSH if needed) first."""
        if self._sftp_conn is not None:
            return self._sftp_conn
        async with self._opening(self._sftp_lock) as check_current:
            if self._sftp_conn is not None:
                return self._sftp_conn
            conn = await self.ssh()
            logger.debug(f"Starting SFTP client for {self._name}")
            sftp = await conn.start_sftp_client(**self._sftp_options._kwargs())  # noqa: SLF001 — intra-package access to SftpOptions._kwargs
            await self._attach(_Detached.only(sftp=sftp), check_current=check_current)
            logger.debug(f"SFTP client connected for {self._name}")
            return sftp

    def has_direct_cred(self, *, user: str) -> bool:
        """Whether *user* can authenticate an SSH transport of their own.

        The question ``_direct_cred_for`` answers by raising. A caller
        choosing between a session over *user*'s own ssh login and a
        switched shell needs the answer without the exception: a *user* no
        credential entry names has no ssh login of their own, so the answer
        is ``False`` and the caller switches to them (``su``), as
        ``run(user=...)`` does.
        """
        if cred_for(self._creds, user, "ssh") is None:
            return False
        direct, hops = resolve_chain(self._creds, target_login=user, protocol="ssh")
        return not hops and direct.login == user

    def _direct_cred_for(self, user: str) -> Cred:
        """Resolve the cred to authenticate an SSH transport as *user* — zero hops or refuse.

        ``resolve_chain`` answers both halves: an unknown login raises its own
        loud error; a known login reachable only through proxy hops refuses
        here, because connection-level auth cannot replay interactive hops
        (spec 2026-09-01 §2.4) — ``login(user=...)``/``as_user`` CAN, and the
        message says so.
        """
        direct, hops = resolve_chain(self._creds, target_login=user, protocol="ssh")
        if hops or direct.login != user:
            raise LoginProxyError(
                f"{self._name}: user {user!r} has no directly-loginable cred "
                f"(resolves via {direct.login!r} + {len(hops)} hop(s)); "
                f"stateless per-user auth cannot replay proxy hops — use "
                f"login(user=...) or as_user() instead"
            )
        return direct

    async def ssh_as(self, *, user: str) -> "SSHClientConnection":
        """Return a cached SSH connection AUTHENTICATED AS *user* (spec 2026-09-01 §3).

        Separate from :meth:`ssh` (the login-target connection) and keyed by
        login. Same ip/tunnel path; same double-checked-locking shape as the
        primary slots. Closed by :meth:`close` with everything else.
        """
        conn = self._user_ssh_conns.get(user)
        if conn is not None:
            return conn
        lock = self._user_locks.setdefault(user, asyncio.Lock())
        async with self._opening(lock) as check_current:
            conn = self._user_ssh_conns.get(user)
            if conn is not None:
                return conn
            direct = self._direct_cred_for(user)
            logger.debug(f"Connecting to {self._name} via SSH as {user!r}")
            tunnel = None
            if self._hop is not None:
                tunnel = await self._ensure_tunnel()
            kwargs: dict[str, Any] = {"username": direct.login, "tunnel": tunnel}
            tag = f"{self._name} as {user!r}"
            conn = await connect_and_describe(
                tag,
                self._ip,
                kwargs,
                self._ssh_options,
                password=direct.password,
                alias=self._host_id,
                check_current=check_current,
            )
            await self._attach(_Detached.only(user_ssh={user: conn}), check_current=check_current)
            return conn

    async def sftp_as(self, *, user: str) -> "SFTPClient":
        """Return a cached SFTP client on :meth:`ssh_as`'s connection for *user*."""
        sftp = self._user_sftp_conns.get(user)
        if sftp is not None:
            return sftp
        lock = self._user_locks.setdefault(f"{user}\x00sftp", asyncio.Lock())
        async with self._opening(lock) as check_current:
            sftp = self._user_sftp_conns.get(user)
            if sftp is not None:
                return sftp
            conn = await self.ssh_as(user=user)
            sftp = await conn.start_sftp_client(**self._sftp_options._kwargs())  # noqa: SLF001 — intra-package access to SftpOptions._kwargs
            await self._attach(_Detached.only(user_sftp={user: sftp}), check_current=check_current)
            return sftp

    async def ftp(self) -> "aioftp.Client":
        """Return the live FTP client, opening it if needed."""
        import aioftp

        if self._ftp_conn is not None:
            return self._ftp_conn
        async with self._opening(self._ftp_lock) as check_current:
            if self._ftp_conn is not None:
                return self._ftp_conn
            cred = self.transport_cred_for(protocol="ftp") or LOGINLESS
            ftp_port = self._ftp_options.port
            client_kwargs = self._ftp_options._client_kwargs()  # noqa: SLF001 — intra-package access to FtpOptions._client_kwargs
            if self._hop is not None:
                host, port = "localhost", await self._forward_port(ftp_port)
                client: aioftp.Client = _build_tunneled_ftp_client_cls()(
                    hop=self._hop,
                    dest_host=self._ip,
                    check_current=check_current,
                    **client_kwargs,
                )
                logger.debug(f"Connecting to {self._name} via FTP (tunneled)")
            else:
                host, port = self._ip, ftp_port
                client = aioftp.Client(**client_kwargs)
                logger.debug(f"Connecting to {self._name} via FTP")
            try:
                await client.connect(host, port)
                check_current()
                await self._login_ftp(client, cred)
            except BaseException:
                # The control socket is open from inside ``connect()`` on: it
                # awaits the server's greeting after storing it. Until the slot
                # below holds the client nothing else would close it, and a
                # transport collected at some later, unrelated point is a
                # ResourceWarning that pytest's ``[unraisable]`` plugin raises
                # onto whatever test is running then.
                self._dispose_now(_Detached.only(ftp=client))
                raise
            await self._attach(_Detached.only(ftp=client), check_current=check_current)
            logger.debug(f"FTP connected to {self._name}")
            return client

    async def _login_ftp(self, client: "aioftp.Client", cred: Cred) -> None:
        """Log *client* in with *cred*; a refusal names the host, the login and the protocol."""
        import aioftp

        try:
            await client.login(
                cred.login, cred.password.get_secret_value() if cred.password else ""
            )
        except aioftp.StatusCodeError as err:
            # A refused login is otto's to explain, not aioftp's. aioftp's own
            # message is "Waiting for ('230',) but got ('530',) ['Login
            # incorrect']" -- which names no host, no login and not the
            # protocol, on the one failure a scoped cred makes likely (ftp
            # picks its own entry, so the account that was refused is NOT
            # necessarily the one the lab reads as the host's). The password
            # is never named; the received status
            # code is, because 530 (refused) and 421 (service unavailable) are a
            # wrong cred and a wrong server, and the fix differs.
            codes = ", ".join(str(c) for c in err.received_codes)
            raise LoginProxyError(
                f"{self._name}: ftp login refused for {cred.login!r} ({codes})"
            ) from err

    def _check_generation(self, *, generation: int) -> None:
        """Refuse to go on for work that began in *generation* once a teardown has ended it.

        Every :meth:`close` and :meth:`abandon` ends the current generation.
        A connection opened for that work now would have no owner left to close
        it. The manager itself stays usable: work that begins after the
        teardown connects anew.
        """
        if generation != self._generation:
            raise HopTransportTornDownError(
                f"{self._name}: the host's connections were closed while they were in use"
            )

    def _admit(self) -> None:
        """Refuse new work while a :meth:`close` is under way.

        That close has taken its inventory, so a connection, tunnel or forward
        made beside it would be left on a manager the closer is about to let
        go of.
        """
        if self._closes_under_way:
            raise HopTransportTornDownError(
                f"{self._name}: the host's connections are being closed; "
                f"connect again once the close has finished"
            )

    def _begin_work(self) -> "Callable[[], None]":
        """Admit work on this manager's connections; return the check that they are still its own.

        For whoever opens something on them over more than one await, a
        session or a transfer included: call the check after each wait, before
        anything more is opened or kept. It raises once a teardown has ended
        the generation the work began in (:meth:`_check_generation`).
        """
        self._admit()
        return functools.partial(self._check_generation, generation=self._generation)

    @contextlib.asynccontextmanager
    async def _opening(self, lock: asyncio.Lock) -> "AsyncGenerator[Callable[[], None], None]":
        """Hold *lock* for one open of a cached connection; yield its :meth:`_begin_work` check.

        Every open goes in through here and stores its connection with
        :meth:`_attach`.
        """
        async with hold_while_current(lock, self._begin_work()) as check_current:
            yield check_current

    async def _attach(self, opened: "_Detached", *, check_current: "Callable[[], None]") -> None:
        """Put a newly opened connection into its slot: :meth:`_detach`'s inverse.

        A teardown that overtook the open could not dispose of a connection
        that did not exist yet, and nothing would after it, so *opened* is
        disposed of here and the open raises (*check_current*). A telnet or
        console client is closed as after a failed open: drained, and logged
        out where it logged in, or the line would be left at a shell. That is
        best effort through a hop, which the teardown closes without waiting
        for it. There is no await between a check that passes and the store.
        """
        try:
            check_current()
        except HopTransportTornDownError:
            try:
                for client in (opened.telnet, opened.console):
                    if client is not None:
                        with contextlib.suppress(Exception):
                            await client.close()
            finally:
                self._dispose_now(opened)
            raise
        if opened.sftp is not None:
            self._sftp_conn = opened.sftp
        if opened.ssh is not None:
            self._ssh_conn = opened.ssh
        if opened.ftp is not None:
            self._ftp_conn = opened.ftp
        if opened.telnet is not None:
            self._telnet_conn = opened.telnet
        if opened.console is not None:
            self._console_conn = opened.console
        self._user_sftp_conns.update(opened.user_sftp)
        self._user_ssh_conns.update(opened.user_ssh)

    async def _release_dead(
        self, client: "TelnetClient | ConsoleClient", *, check_current: "Callable[[], None]"
    ) -> None:
        """Release a cached line client that is no longer alive, before its slot is dialled again.

        Best effort: ``close()`` is idempotent and clears the reader and
        writer, so a partial close does not linger. It can wait, so
        *check_current* follows it: a dial once a teardown has run would
        take a one-client line, and open a hop, that nobody releases.
        """
        with contextlib.suppress(Exception):
            await client.close()
        check_current()

    def abandon_ftp(self, *, client: "aioftp.Client") -> None:
        """Close *client*, whose replies no longer match its commands, and stop handing it out.

        The next :meth:`ftp` opens and logs in a new one. A client another
        caller has opened since stays: only *client* itself is taken out of the
        slot. No await and no logout, so it is safe while a cancellation is on
        its way out. It clears this manager's own slot: a subclass that caches a
        client elsewhere must drop its own.
        """
        if self._ftp_conn is client:
            self._ftp_conn = None
        self._dispose_now(_Detached.only(ftp=client))
        logger.debug(f"Abandoned the FTP connection to {self._name}")

    async def telnet_target(self) -> TelnetTarget:
        """Where a NEW telnet client must dial to reach this device.

        The device's own ip and ``telnet_options.port`` when it is directly
        reachable; ``"localhost"`` and a forwarded local port when it sits
        behind a hop, whose console is only reachable through the tunnel.

        This exists as a method — rather than as the six inline lines it
        replaces — because it had TWO callers and only one of them made the
        decision. :meth:`telnet` (the default session's transport) forwarded;
        ``SessionManager.open_session`` (every NAMED session, and therefore the
        whole telnet exec pool that backs ``UnixHost.exec`` and the nc
        transfers) hand-rolled ``TelnetClient(connections.ip, ...)`` with no
        forward and no ``connect_port``. For a hop-fronted telnet host that
        dials the address literally: a BusyBox bed guest's ``ip`` is an address
        on a /30 that exists ONLY on test1, so dialling it from here reaches
        nothing at all, while ``run`` — which forwards — works perfectly.
        Measured 2026-08-21 against bb1350, when the guests were still reached
        through a QEMU hostfwd and their ``ip`` was ``127.0.0.1``: ``exec``
        raised ``ConnectionRefusedError [Errno 111] Connect call failed
        ('127.0.0.1', 2335)`` against the DEV VM's own loopback. The addressing
        has since moved onto real TAP NICs and the defect's shape is unchanged
        — a literal dial is a dial at the wrong machine either way.

        The defect was invisible until this bed existed. otto's other
        hop-fronted telnet devices are the Zephyr consoles, which are
        single-client and only ever use the default session; the BusyBox guests
        are the first that both sit behind a hop and open named sessions.

        Forwards are cached per destination by
        the hop transport's ``forward_port`` (:mod:`otto.host.transport`), so a pool of
        exec sessions shares one listener rather than taking one each.
        """
        remote_port = self._telnet_options.port
        if self._hop is not None:
            return TelnetTarget("localhost", await self._forward_port(remote_port), forwarded=True)
        return TelnetTarget(self._ip, remote_port)

    def _new_telnet_client(
        self,
        target: TelnetTarget,
        *,
        credentials: "tuple[str, SecretStr | None]",
        options: TelnetOptions | None = None,
    ) -> TelnetClient:
        """Build a telnet client dialling *target* as *credentials*, not yet connected.

        The one construction of a telnet client: the cached one
        (:meth:`telnet`), a named session's and an interactive login's. A
        client the caller asks for here is the caller's to open and to close.
        *credentials* are the ``(login, password)`` the caller chose, and may
        have checked, so nothing is chosen here. *options* replace the
        manager's for a caller that varies one of them.
        """
        user, password = credentials
        return TelnetClient(
            target.host,
            user=user,
            password=password,
            options=self._telnet_options if options is None else options,
            connect_port=target.port,
            forwarded=target.forwarded,
            answers_held=lambda: self._unanswered,
            release_quiet=self._release_quiet,
        )

    def _leave_output_unanswered(self) -> None:
        """Answer no output on any stream, open or new, until :meth:`close` has closed them all.

        A wrong ``accepts_iac_nop`` changes what otto types, also what a close types,
        so a survey measures and closes without it.
        """
        self._unanswered = True

    async def telnet(self) -> TelnetClient:
        """Return the live TelnetClient, opening it if needed.

        Telnet has no channel multiplexing — the underlying TCP connection
        and the TelnetClient are 1:1, so when a TelnetSession built on this
        client closes its writer (or the peer closes the connection), the
        cached client becomes stale. Rechecking ``alive`` here catches that
        case and reconnects, rather than handing back a dead client.
        """
        if self._telnet_conn is not None and self._telnet_conn.alive:
            return self._telnet_conn
        async with self._opening(self._telnet_lock) as check_current:
            if self._telnet_conn is not None and not self._telnet_conn.alive:
                await self._release_dead(self._telnet_conn, check_current=check_current)
                self._telnet_conn = None

            if self._telnet_conn is not None:
                return self._telnet_conn

            cred = self.transport_cred_for(protocol="telnet") or LOGINLESS
            try:
                target = await self.telnet_target()
            except BaseException as exc:
                # The jump's tunnel or its forward failed: the host's own open never
                # started. Through the rule, never a bare True: it alone decides.
                self._note_failed_open(started=False, seen=_NOTHING_SEEN, cut=_is_cut(exc))
                raise
            logger.debug(f"Connecting to {self._name} via telnet")
            client = self._new_telnet_client(target, credentials=(cred.login, cred.password))
            # Don't publish the cached attribute until ``connect()`` succeeds.
            # ``connect()`` runs login (~1 s on real hardware), and a caller-
            # level ``wait_for`` cancellation lands somewhere in that handshake
            # — leaving the client at the login prompt with the writer still
            # open. ``alive`` only inspects the writer, so the next call would
            # reuse the half-built client and get the login banner echoed back
            # instead of a shell. Tear down on any exception (including
            # CancelledError) so the next call rebuilds cleanly.
            # Only a byte proves the device's telnet server answered: through a
            # hop the local forward accepts before its channel to the device
            # opens, so an open transport says nothing here. A single-client
            # console's bridge answers whatever the device behind it is doing.
            answers_for_device = not single_client("telnet", self._telnet_options)
            try:
                await client.connect()
            except BaseException as exc:
                seen = _OpenSeen(opened=False, answered=answers_for_device and client.answered)
                self._note_failed_open(started=True, seen=seen, cut=_is_cut(exc))
                with contextlib.suppress(Exception):
                    await client.close()
                raise
            self._may_be_up = True
            await self._attach(_Detached.only(telnet=client), check_current=check_current)
            logger.debug(f"Connected to {self._name} via telnet")
            return client

    def _resolved_console_endpoint(self) -> ConsoleEndpoint:
        """Resolve the console endpoint on first use; cached for this manager's life."""
        if self._console_endpoint is None:
            if self._console_endpoint_factory is None:
                raise RuntimeError(f"{self._name}: term 'console' needs a console endpoint")
            self._console_endpoint = self._console_endpoint_factory()
        return self._console_endpoint

    async def console_target(self) -> TelnetTarget:
        """Where a NEW console client must dial: see ``ConsoleOptions.dial``.

        ``dial: ssh`` forwards ``localhost:port`` through the tunnel INTO the
        console server, so the destination resolves on the server and a
        listener bound on its loopback is reachable. ``dial: direct`` dials
        ``server_ip:port`` -- through the server's own hop chain when it has
        one, else straight from here. This host's own ``ip`` and ``hop`` play
        no part. Forwards are held by the endpoint's hop transport and
        released when :meth:`close` closes it.

        A tunnel that cannot be built (server down, bad SSH cred, a hop in
        its chain unreachable) raises :class:`~otto.host.errors.ConsoleError`
        naming the console and the server -- an unreachable server needs a
        different fix from a busy line. How long building it may take is the
        server's (and its hops') ``ssh_options.connect_timeout``, exactly as
        for a host's own hop.
        """
        opts = self._console_options
        ep = self._resolved_console_endpoint()
        if opts.dial == "ssh":
            if ep.hop is None:
                raise RuntimeError(
                    f"{self._name}: dial=ssh needs a hop transport into the console server"
                )
            port = await self._console_forward(ep.hop, "localhost")
            return TelnetTarget("localhost", port, forwarded=True)
        if ep.hop is not None:
            port = await self._console_forward(ep.hop, ep.server_ip)
            return TelnetTarget("localhost", port, forwarded=True)
        return TelnetTarget(ep.server_ip, opts.port)

    async def _console_forward(self, hop: "HopTransport", dest_host: str) -> int:
        """Forward ``dest_host:port`` through *hop*; a tunnel failure names the console server."""
        from .errors import ConsoleError

        self._admit()
        opts = self._console_options
        try:
            return await hop.forward_port(dest_host, dest_port=opts.port)
        except (ConsoleError, HopTransportTornDownError):
            raise
        except Exception as exc:
            from .console import console_prefix  # off the CLI startup import graph on purpose

            prefix = console_prefix(self._name, opts.server, opts)
            raise ConsoleError(
                f"{prefix}could not tunnel to console server {opts.server!r}: {exc}"
            ) from exc

    def _new_console_client(
        self, target: TelnetTarget, *, credentials: "tuple[str, SecretStr | None]"
    ) -> "ConsoleClient":
        """Build a console client dialling *target* as *credentials*, not yet open.

        The console's :meth:`_new_telnet_client`: the cached client
        (:meth:`console`) and the one a verb that bridges or resets the line
        owns for its duration are both built here.
        """
        from .console import ConsoleClient  # off the CLI startup import graph on purpose

        opts = self._console_options
        user, password = credentials
        return ConsoleClient(
            host=target.host,
            port=target.port,
            forwarded=target.forwarded,
            answers_held=lambda: self._unanswered,
            user=user,
            password=password,
            options=opts,
            name=self._name,
            server=opts.server,
            release_quiet=self._release_quiet,
        )

    async def console(self) -> "ConsoleClient":
        """Return the live ConsoleClient, opening (and logging in) if needed.

        Same shape as :meth:`telnet`: a single connection (a serial line is
        single-client), ``alive`` rechecked, and the cached attribute
        published only after the open and login succeed, with the client
        torn down on any exception (including cancellation) so the next call
        rebuilds cleanly rather than reusing a half-logged-in line.
        """
        if self._console_conn is not None and self._console_conn.alive:
            return self._console_conn
        async with self._opening(self._console_lock) as check_current:
            if self._console_conn is not None and not self._console_conn.alive:
                await self._release_dead(self._console_conn, check_current=check_current)
                self._console_conn = None
            if self._console_conn is not None:
                return self._console_conn
            opts = self._console_options
            cred = self.transport_cred_for(protocol="console") or LOGINLESS
            target = await self.console_target()
            logger.debug(f"Connecting to {self._name} via console {opts.server}:{opts.port}")
            client = self._new_console_client(target, credentials=(cred.login, cred.password))
            try:
                await client.connect()
            except BaseException:
                with contextlib.suppress(Exception):
                    await client.close()
                raise
            await self._attach(_Detached.only(console=client), check_current=check_current)
            logger.debug(f"Connected to {self._name} via console")
            return client

    def abandon_console(self) -> None:
        """Drop the cached console client and release its line now, synchronously.

        The synchronous counterpart of the console step in :meth:`close`, for
        a caller replacing this manager that cannot await (see
        ``ConsoleClient.abort()``). No-op when no console client is cached.
        """
        console, self._console_conn = self._console_conn, None
        if console is not None:
            console.abort()

    def abandon(self) -> None:
        """Release, synchronously, everything this manager holds, with no I/O.

        For a caller dropping this manager unclosed (a rebuild, a forced
        run's abandonment): every cached slot is detached first, so a close
        that runs on this manager afterwards finds nothing, and then each is
        disposed of without a drain. The target's primary and per-user ssh
        connections are aborted, its telnet and console clients release their
        line, its ftp client's socket is closed, and last every hop transport,
        the console server's and the host's own, is aborted. A disposal of the
        target's own connections that fails is logged at debug level and
        never skips the ones behind it: on a closed loop the socket is then
        closed when it is garbage-collected. A hop's abort is a teardown step
        (:func:`teardown_step`), whose failure is a warning.

        A connection still being opened is in no slot yet: its own open
        disposes of it, so a one-client line can stay taken
        for a moment after this returns.
        """
        self._dispose_now(self._detach())
        self._abort_hops()

    def _detach(self) -> "_Detached":
        """Take every cached connection out of its slot, with no await: one inventory.

        :meth:`close` and :meth:`abandon` both start here, so a slot either of
        them took is never seen again by a later close or abandonment. It ends
        the generation (:meth:`_check_generation`) before anything can yield, so
        a connection still being opened is disposed of by its own open
        (:meth:`_attach`), not cached.
        """
        self._generation += 1
        held = _Detached(
            sftp=self._sftp_conn,
            ssh=self._ssh_conn,
            ftp=self._ftp_conn,
            telnet=self._telnet_conn,
            console=self._console_conn,
            user_sftp=self._user_sftp_conns,
            user_ssh=self._user_ssh_conns,
        )
        self._sftp_conn = self._ssh_conn = None
        self._ftp_conn = self._telnet_conn = self._console_conn = None
        self._user_sftp_conns, self._user_ssh_conns = {}, {}
        self._user_locks = {}
        return held

    def _dispose_now(self, held: "_Detached") -> None:
        """Dispose of detached connections synchronously, each on its own guard.

        No drain and no logout: telnet and console clients release their
        line at once (a client whose release another closer already took is
        left to it), ssh connections are aborted (:func:`abort_ssh_connection`)
        and the ftp client's socket is closed. The sftp clients ride their ssh
        connection and go with it.
        """
        # (step, connection, how to dispose of it): the method is looked up under
        # the guard too, so a double or backend lacking it cannot skip the rest.
        steps: "list[tuple[str, Any, Callable[[Any], None]]]" = [
            ("telnet", held.telnet, lambda client: client.abort()),
            ("console", held.console, lambda client: client.abort()),
            *(
                (f"ssh-as-{login}", conn, abort_ssh_connection)
                for login, conn in held.user_ssh.items()
            ),
            ("ssh", held.ssh, abort_ssh_connection),
            ("ftp", held.ftp, lambda client: client.close()),
        ]
        for what, conn, dispose in steps:
            if conn is None:
                continue
            try:
                dispose(conn)
            except Exception as exc:  # noqa: BLE001 — one disposal never skips the rest
                logger.debug(f"{self._name}: {what} abort failed (non-fatal): {exc!r}")

    def _owned_hops(self) -> "list[tuple[str, HopTransport]]":
        """Name the hop transports this manager owns, in release order.

        The console server's hop, then the host's own: :meth:`close` closes
        them in this order, last of all, and :meth:`_abort_hops` aborts them.
        """
        endpoint = self._console_endpoint
        named = [("console hop", None if endpoint is None else endpoint.hop), ("hop", self._hop)]
        return [(what, hop) for what, hop in named if hop is not None]

    def _abort_hops(self) -> None:
        """Abort every hop this manager owns (:meth:`_owned_hops`), each guarded."""
        for what, hop in self._owned_hops():
            with teardown_step(self._name, f"{what} abort"):
                hop.abort()

    async def forward_port(self, *, dest_port: int) -> int:
        """Forward a local ephemeral port to ``self._ip:dest_port`` through the tunnel.

        This is the public interface for protocols (like netcat) that need
        additional port forwards beyond the standard ones managed internally.

        Returns the local port number to connect to.

        Raises ``RuntimeError`` if no tunnel is configured.
        """
        if self._hop is None:
            raise RuntimeError(f"{self._name}: forward_port requires a tunnel (hop)")
        return await self._forward_port(dest_port)

    def unforward_port(self, *, dest_port: int) -> None:
        """Release a forward taken out by :meth:`forward_port`.

        The counterpart a per-transfer caller needs: without it a forward
        lives until the host closes, so a bulk netcat put strands one
        listening socket per file for the rest of the session.  Tolerant by
        design — no tunnel, or a destination that was never forwarded, is a
        no-op, so a caller can release unconditionally from its cleanup path
        without first working out whether it took one.

        Only for forwards a caller owns end to end.  The ftp and telnet
        forwards are held by their own cached clients and must not be
        released per-operation.
        """
        if self._hop is None:
            return
        self._hop.unforward_port(self._ip, dest_port=dest_port)
        logger.debug(f"Released forward to {self._ip}:{dest_port} for {self._name}")

    async def close(self) -> None:
        """Close all open connections, port forwards, and the tunnel.

        Every step is individually guarded (log-and-continue) so one raising
        step — e.g. ``ftp.quit()`` on a dead socket — cannot skip the steps
        behind it, in particular the SSH-hop teardown (chaos spec: teardown
        chain robustness). Cached slots are cleared take-then-clear BEFORE
        each close attempt so a failing close can't leave a half-dead
        connection cached for reuse.

        The telnet and console clients are released first, before any other
        await: their release drains the line to quiet, and a stream forwarded
        through a hop must not lose that hop mid-drain. A client another task
        is already releasing (a session closing the same cached client) is
        waited for, so the hops still close last.

        ``CancelledError`` is not guarded: a force-abandoned teardown stops
        the chain, loudly. Nothing closes this manager afterwards, so on the
        way out it disposes of everything it detached as :meth:`abandon`
        does, without a drain (a telnet or console client whose release was
        already under way, or already ended, is left to it), then aborts its
        hops.

        Until it returns every new open is refused. A second
        close waits for the first, whose drain needs the hops the second would
        otherwise close under it.
        """
        self._closes_under_way += 1
        try:
            async with self._close_lock:
                await self._close_all()
        finally:
            self._closes_under_way -= 1
            self._unanswered = False

    async def _close_all(self) -> None:
        """Run one :meth:`close`: take the inventory, then release each connection in turn."""
        held = self._detach()
        sftp, ssh, ftp, telnet, console = held.sftp, held.ssh, held.ftp, held.telnet, held.console

        try:
            if telnet:
                with teardown_step(self._name, "telnet"):
                    await telnet.close()

            if console:
                with teardown_step(self._name, "console"):
                    await console.close()

            for login, client in held.user_sftp.items():
                with teardown_step(self._name, f"sftp-as-{login}"):
                    client.exit()

            for login, conn in held.user_ssh.items():
                with teardown_step(self._name, f"ssh-as-{login}"):
                    await teardown_ssh_connection(conn)

            if sftp:
                with teardown_step(self._name, "sftp"):
                    sftp.exit()

            if ssh:
                with teardown_step(self._name, "ssh"):
                    # The zombie-transport mitigation is the primitive's; see it.
                    await teardown_ssh_connection(ssh)

            if ftp:
                with teardown_step(self._name, "ftp"):
                    try:
                        await result_within(ftp.quit(), _FTP_QUIT_WAIT)
                    except asyncio.TimeoutError:
                        logger.debug(f"{self._name}: no answer to the ftp QUIT; closing the socket")
                    finally:
                        # aioftp closes the socket only after a QUIT that worked.
                        self._dispose_now(_Detached.only(ftp=ftp))

            for what, hop in self._owned_hops():
                with teardown_step(self._name, what):
                    await hop.close()
        except asyncio.CancelledError:
            # Each disposal is sync and a no-op on what a step above already
            # released (a taken stream, a closed connection), so this frees
            # only what no step has reached.
            self._dispose_now(held)
            self._abort_hops()
            raise

        # NOTE: the asyncssh zombie ``_SelectorSocketTransport`` is handled by
        # :func:`~otto.host.transport.teardown_ssh_connection`, which every ssh
        # step above goes through: it closes the connection's
        # ``asyncio_transport`` explicitly, so asyncio's own
        # ``_SelectorSocketTransport.__del__`` finalizer is a no-op. That
        # remains REQUIRED after the removal of ``RemoteHost.__del__`` — do not
        # delete it as "dead ``__del__`` scaffolding". We deliberately do *not*
        # call ``gc.collect()`` here: a process-wide collection sweeps up every
        # leaked object in the interpreter — including sockets/loops leaked by
        # unrelated tests — firing their ``__del__`` and letting pytest's
        # ``[unraisable]`` plugin escalate those warnings into a flake on
        # whatever test happens to be calling ``close()``.


@dataclass(frozen=True)
class _Detached:
    """Connections in no slot: taken out of theirs, or newly opened and not yet put in.

    Every field is required, so a slot :meth:`ConnectionManager._detach` forgets
    is an error and not a leak.
    """

    sftp: "SFTPClient | None"
    ssh: "SSHClientConnection | None"
    ftp: "aioftp.Client | None"
    telnet: "TelnetClient | None"
    console: "ConsoleClient | None"
    user_sftp: "dict[str, SFTPClient]"
    user_ssh: "dict[str, SSHClientConnection]"

    @classmethod
    def only(cls, **one: Any) -> "_Detached":
        """Just the connection named in *one*, by its field: the rest stay in their slots."""
        nothing = cls(
            sftp=None, ssh=None, ftp=None, telnet=None, console=None, user_sftp={}, user_ssh={}
        )
        return replace(nothing, **one)


class _UserConnections:
    """A per-user view over a :class:`ConnectionManager` for transfer backends.

    Delegates everything to the primary manager except the two auth-carrying
    accessors: ``ssh()``/``sftp()`` return the *user*'s own connection, so an
    unchanged scp/sftp/nc backend runs over it and files land owned by the
    user (spec 2026-09-01 §4). ``ftp()`` refuses — that client authenticates
    separately with its own creds. Not a subclass: delegation via
    ``__getattr__`` keeps this immune to manager fields it never heard of.
    """

    def __init__(self, primary: "ConnectionManager", user: str) -> None:
        self._primary = primary
        self._user = user

    async def ssh(self) -> "SSHClientConnection":
        return await self._primary.ssh_as(user=self._user)

    async def sftp(self) -> "SFTPClient":
        return await self._primary.sftp_as(user=self._user)

    async def ftp(self) -> "NoReturn":
        raise NotImplementedError(
            f"{self._primary._name}: put/get(user=...) over ftp — "  # noqa: SLF001 — sibling class in the same module
            f"the ftp backend authenticates separately with its own creds"
        ) from None

    def __getattr__(self, name: str) -> "Any":
        return getattr(self._primary, name)


@final
@dataclass(frozen=True)
class TermMetadata:
    """What a term backend declares: the families it serves, whether it logs in, how it is reached.

    Static: read with ``TERM_BACKENDS.peek(name).metadata`` without importing
    the backend's class.
    """

    host_families: frozenset[str]
    """The non-empty set of host families this term serves (``unix``, ``embedded``)."""

    authenticates: bool
    """Whether this term performs its own login with a cred (spec 2026-09-13 cred-scope §2.1).

    ``ssh`` and ``telnet`` do. A term that never authenticates (a raw serial
    console) declares ``False`` and cannot be named as a cred's scope.
    """

    dials_host: bool = True
    """Whether this term is reached by dialling the HOST's own address.

    ssh and telnet are; a console term is addressed at its console SERVER, so
    a port survey of the host has nothing to dial for it.
    """


class TermBackendError(OttoError):
    """A term backend could not be built."""


class TermConstructionError(TermBackendError, ValueError):
    """Building a term backend failed; the message names the stage, the backend and its origin.

    The stages are lookup (the name is not registered), resolution (a
    registered reference failed to import), construction (its ``create``
    raised) and result (``create`` returned something that is not a
    :class:`ConnectionManager`). The cause is chained.
    """


def _describe_parse_error(exc: Exception) -> str:
    """Describe a configuration that failed to parse, never quoting the rejected value.

    A term backend takes no configuration, so the registry never parses one;
    the registry requires the describer all the same.
    """
    from pydantic import ValidationError  # lazy: this module stays free of pydantic

    from ..models.base import compact_validation_error

    if isinstance(exc, ValidationError):
        return compact_validation_error(exc)
    return f"{type(exc).__name__} (its message is not shown: it may quote the rejected value)"


def _check_term_result(name: str, obj: object) -> None:
    """Refuse a built object that is not a :class:`ConnectionManager`."""
    if not isinstance(obj, ConnectionManager):
        raise TypeError(
            f"term backend {name!r} built a {type(obj).__name__}, not a ConnectionManager"
        )


def _validate_term_metadata(name: str, metadata: TermMetadata) -> None:
    """Refuse term declarations that could never be honoured."""
    if not metadata.host_families:
        raise ValueError(
            f"register_term_backend({name!r}): host_families is empty; "
            f"a term backend must declare at least one host family "
            f"(e.g. frozenset({{'unix'}}))."
        )
    if not isinstance(metadata.authenticates, bool):
        raise ValueError(  # noqa: TRY004 — this registry refuses with ValueError uniformly (see host_families above)
            f"register_term_backend({name!r}): authenticates must be a bool "
            f"(True when the term logs in with a cred, as ssh and telnet do)."
        )
    if not isinstance(metadata.dials_host, bool):
        raise ValueError(  # noqa: TRY004 — this registry refuses with ValueError uniformly (see host_families above)
            f"register_term_backend({name!r}): dials_host must be a bool "
            f"(True when the term is reached by dialling the host's own address, "
            f"as ssh and telnet are)."
        )


def _check_term_entry(
    name: str,
    entry: "BackendEntry[TermContext, ConnectionManager, TermMetadata]",
    proposed: "Proposed[BackendEntry[TermContext, ConnectionManager, TermMetadata]]",
) -> None:
    """``TERM_BACKENDS``' validate: a term is a class backend whose declarations hold.

    It reads only the metadata, so a backend registered by reference is
    checked without importing it.
    """
    del proposed
    if not isinstance(entry.metadata, TermMetadata):
        raise TypeError(
            f"register_term_backend({name!r}): the entry's metadata is a "
            f"{type(entry.metadata).__name__}, not a TermMetadata"
        )
    if entry.cls is None:
        raise ValueError(
            f"register_term_backend({name!r}): a term backend is a class "
            "(class_backend()), not a configured factory"
        )
    _validate_term_metadata(name, entry.metadata)


def _check_term_resolved(
    name: str, entry: "BackendEntry[TermContext, ConnectionManager, TermMetadata]"
) -> None:
    """``TERM_BACKENDS``' resolved check: a term registered by reference names a manager class.

    Runs when the reference is first imported, so a reference to anything
    else is refused at resolution, before otto tries to build from it.
    """
    cls = entry.cls
    if not (isinstance(cls, type) and issubclass(cls, ConnectionManager)):
        raise TypeError(
            f"term backend {name!r} resolves to {cls!r}, not a ConnectionManager subclass"
        )


TERM_BACKENDS: "BackendRegistry[TermContext, ConnectionManager, TermMetadata]" = BackendRegistry(
    "term backend",
    register_hint="otto.host.connections.register_term_backend()",
    error=TermConstructionError,
    describe_parse_error=_describe_parse_error,
    result=_check_term_result,
    validate=_check_term_entry,
    check_resolved=_check_term_resolved,
)
"""Every term backend, by the name a host's ``term`` selects."""


@registration_boundary
def register_term_backend(
    name: str,
    cls: "type[ConnectionManager] | Ref",
    *,
    host_families: frozenset[str],
    authenticates: bool,
    dials_host: bool = True,
    overwrite: bool = False,
) -> None:
    """Make a custom connection backend available to lab data under *name*.

    Call from an init module listed in ``.otto/settings.toml`` — the same
    pattern :func:`otto.host.command_frame.register_command_frame` follows.
    Once registered, a host's ``term`` field can select it by name. *cls* is
    the class, or a ``Ref("package.module:Class")`` imported only when a host
    first builds the term.

    *host_families* is the non-empty set of host families this term serves — a
    ``frozenset`` subset of ``{'unix', 'embedded'}``. Because ssh/telnet share
    one ``ConnectionManager`` class, the families are passed here rather than
    read from a class attribute. The host spec validator rejects a term
    applied to a family it does not serve (e.g. ``ssh`` on an embedded host);
    an empty *host_families* could never validate on any host, so it is
    rejected here.

    *authenticates* states whether this term logs in with a cred; it decides
    whether a cred may be scoped to this term (spec 2026-09-13 cred-scope
    §2.1). Required, like *host_families*, so the declaration is stated rather
    than inferred; a non-bool is refused.

    *dials_host* states whether the survey should dial the HOST's own address
    to find this term. ``True`` (the default, and correct for ssh/telnet:
    both live on a port of the host itself). A term reached at some OTHER
    address — a console term dials its console SERVER, not the host — must
    pass ``False`` so the port survey never manufactures a phantom dial for a
    port the host was never going to answer on; a non-bool is refused, like
    *authenticates*.

    The declarations are checked here, before anything is imported. *overwrite*
    replaces an existing registration under *name* deliberately (e.g. a
    built-in); by default a duplicate name raises
    :class:`~otto.registry.DuplicateRegistration`.
    """
    TERM_BACKENDS.register(
        name=name,
        entry=class_backend(
            cls=cls,
            metadata=TermMetadata(
                host_families=host_families,
                authenticates=authenticates,
                dials_host=dials_host,
            ),
        ),
        overwrite=overwrite,
    )


def build_term_backend(*, name: str, ctx: TermContext) -> ConnectionManager:
    """Build the connection backend registered under *name* for *ctx*.

    Raises:
        TermConstructionError: If *name* is not registered (the message lists
            registered names and suggests near-misses), its class fails to
            import, its ``create`` raises, or ``create`` returns something
            that is not a :class:`ConnectionManager`. The message names the
            stage and the module that registered the backend; the cause is
            chained.
    """
    return TERM_BACKENDS.build(prepared=TERM_BACKENDS.prepare(name=name, raw={}, env=ctx))


def _register_builtin_term_backends() -> None:
    """Register otto's built-in term backends as values.

    Their class, :class:`ConnectionManager`, is defined in this module, so a
    reference would defer no import. ``TERM_BACKENDS``' validate checks their
    declarations here, at registration, exactly as it checks a plugin's.
    """
    manager = ConnectionManager
    for name, metadata in [
        ("ssh", TermMetadata(frozenset({"unix"}), authenticates=True)),
        ("telnet", TermMetadata(frozenset({"unix", "embedded"}), authenticates=True)),
        (
            "console",
            TermMetadata(frozenset({"unix", "embedded"}), authenticates=True, dials_host=False),
        ),
    ]:
        TERM_BACKENDS.register(name=name, entry=class_backend(cls=manager, metadata=metadata))


_register_builtin_term_backends()
