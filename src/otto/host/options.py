"""
Connection option classes for the network protocols otto speaks.

Each protocol (SSH, Telnet, SFTP, SCP, FTP, netcat) has an ``*Options``
dataclass that holds tunable connection parameters. Default-constructed
instances reproduce otto's pre-options behavior exactly, so callers who
do not care about configuration can ignore this module.

For SSH, curated fields cover the common knobs and an ``extra`` dict
plus a ``post_connect`` hook together forward the full power of asyncssh
(kwargs *and* post-connect method calls like port forwarding).

Example::

    host = UnixHost(
        ip="10.0.0.1",
        creds=[Cred(login="admin", password="secret")],
        element=Element(name="lab"),
        ssh_options=SshOptions(port=2222, connect_timeout=5),
        telnet_options=TelnetOptions(auto_window_resize=True),
    )
"""

import logging
import math
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import MISSING, dataclass, field, fields
from typing import TYPE_CHECKING, Any, ClassVar

from pydantic import ConfigDict, SecretStr, ValidationInfo, field_validator
from pydantic.dataclasses import dataclass as pydantic_dataclass
from typing_extensions import final

from ..models.base import as_secret
from ..utils import Opt, unwrap_optional
from .limitation import Limitation

# Instruction modules can name the fleet and run context without importing
# the host implementation just to bind the default on their command methods.
DEFAULT_COMMAND_TIMEOUT = 30.0
"""Default command timeout in seconds, shared with :mod:`otto.host.host`."""

DEPTH_OPT = Opt(
    help=(
        "How many levels open: 1 = id and kind; 2 = also address, transports "
        "and products (for a lab, its links too); 0 = all."
    ),
    min=0,
)
"""The ``--depth`` option shared by the verbs that draw a host block."""


__all__ = [
    "FtpOptions",
    "LocalPortForward",
    "NcOptions",
    "RebootOptions",
    "ScpOptions",
    "SftpOptions",
    "SnmpOptions",
    "SshOptions",
    "TelnetOptions",
]

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from _typeshed import DataclassInstance
    from asyncssh import SSHClientConnection

    from .transfer import NcListenerCheck, NcPortStrategy


_FORWARD_CONFIG = ConfigDict(extra="forbid")


def _forward_port(value: object, info: ValidationInfo) -> object:
    """Run :func:`refuse_non_number` on a forward's port before pydantic coerces it.

    The forwards are pydantic dataclasses, so without this ``"1080"`` would
    load as ``1080`` and ``True`` as ``1``, which every other numeric option
    refuses. The ``TypeError`` becomes a ``ValueError`` so pydantic reports it
    as a validation error, from lab data and from a direct call alike.
    """
    try:
        return refuse_non_number(value, info.field_name or "port", int)
    except TypeError as e:
        raise ValueError(str(e)) from None


def _forward_ports(*names: str) -> Any:
    """Return a ``mode="before"`` validator running :func:`_forward_port` on fields *names*.

    A validator on the class, not an ``Annotated`` field type: the fields stay
    plain ``int`` in the signature and the reference docs.
    """
    return field_validator(*names, mode="before")(_forward_port)


# ---------------------------------------------------------------------------
# SSH
# ---------------------------------------------------------------------------


@final
@pydantic_dataclass(frozen=True, config=_FORWARD_CONFIG, kw_only=True)
class LocalPortForward:
    """An SSH local port forward: listen locally, send to host:port via the remote."""

    listen_host: str
    listen_port: int
    dest_host: str
    dest_port: int

    _ports_are_numbers = _forward_ports("listen_port", "dest_port")


@pydantic_dataclass(frozen=True, config=_FORWARD_CONFIG)
class RemotePortForward:
    """An SSH remote port forward: listen on the remote, send to host:port locally."""

    listen_host: str
    listen_port: int
    dest_host: str
    dest_port: int

    _ports_are_numbers = _forward_ports("listen_port", "dest_port")


@pydantic_dataclass(frozen=True, config=_FORWARD_CONFIG)
class SocksForward:
    """A dynamic SOCKS forward listening on the given local address."""

    listen_host: str
    listen_port: int

    _ports_are_numbers = _forward_ports("listen_port")


_EXTRA_IDENTITY_OVERRIDE_KEYS = frozenset({"username", "tunnel"})
"""``extra`` keys that collide with what the SSH call sites pass explicitly
(the login and the hop tunnel). Before this options layer existed,
duplicating one of these as a kwarg was a ``TypeError``; ``extra`` now wins
silently on conflict (see ``SshOptions.extra``'s docstring), so ``_kwargs()``
logs once instead of staying quiet about it. ``password`` is not among them:
it is refused outright (``SshOptions._reserved_extra``)."""


def field_default(options_cls: "type[DataclassInstance]", name: str) -> Any:
    """Return the default an options class declares for *name*.

    The runtime dataclass is where a transport's defaults are decided, once.
    Its boundary spec (:mod:`otto.host.option_specs`) and the survey's port
    table read them through this rather than restating the values, so a
    default changed here cannot be contradicted anywhere else. A field with
    a ``default_factory`` has no single value to read and is refused.

    Raises:
        TypeError: *name* is not a field of *options_cls*, or has no plain default.
    """
    for f in fields(options_cls):
        if f.name == name:
            if f.default is not MISSING:
                return f.default
            break
    raise TypeError(f"{options_cls.__name__} has no defaulted `{name}` field")


def shadowed_fields(extra: dict[str, Any], cls: "type[DataclassInstance]") -> list[str]:
    """Return the keys of *extra* that *cls* refuses: its fields and its reserved names, sorted.

    ``extra`` is the pass-through for library kwargs otto has not curated; a
    curated field's name in it would make two sources for one value (the
    survey reading ``port`` while the connect dialled ``extra["port"]``).
    A reserved name (the class's ``_reserved_extra``) is a value otto must
    set itself: ``SshOptions`` reserves ``password`` and ``passphrase``,
    which reach asyncssh only from the host's creds, wrapped, and never sit
    raw in a kwargs dict. The options dataclasses refuse such a key when they
    are built and the lab specs (``otto.host.option_specs``) refuse it when
    the lab is read, both through this one rule.
    """
    reserved = getattr(cls, "_reserved_extra")  # noqa: B009 — a ClassVar every options class with an ``extra`` declares
    names = {f.name for f in fields(cls)}.union(reserved)
    return sorted(k for k in extra if k in names)


def refuse_null_known_hosts(value: object) -> object:
    """Return *value*, refusing ``None``, which once turned host-key checking off.

    ``SshOptions.known_hosts`` is a file path; the switch is
    ``verify_host_key``. The runtime options and the lab spec
    (:class:`~otto.models.SshOptionsSpec`) both refuse a ``None`` through
    this, so the message that names the replacement setting is written once.

    Raises:
        ValueError: *value* is ``None``.
    """
    if value is None:
        msg = (
            "SshOptions.known_hosts is a file path and cannot be None; to turn "
            "host-key checking off, set verify_host_key = false"
        )
        raise ValueError(msg)
    return value


def _numeric_kind(annotation: object) -> "type | None":
    """Return ``int`` or ``float`` for a field annotated as one, else ``None``.

    ``| None`` is looked through: optionality is not the field's kind.
    """
    kind = unwrap_optional(annotation)
    return kind if kind in (int, float) else None


def refuse_non_number(value: object, name: str, kind: type = float) -> "int | float":
    """Return *value* for numeric field *name*, refusing it unless it is a real number of *kind*.

    The one type rule for every numeric option field, applied BEFORE any
    coercion: a ``bool`` (an ``int`` subclass, so ``False`` would read as
    ``0``) and a string (``"5"``) are refused, never converted. A ``float``
    field takes an ``int`` or a ``float``. An ``int`` field takes an ``int``
    or a whole-number ``float`` (``2222.0``, as generated lab data often
    spells it), returned as an ``int``; a fractional or non-finite ``float``
    is refused. The runtime dataclasses run it in ``__post_init__`` and the
    lab specs (:mod:`otto.host.option_specs`) run it on the raw table, so lab
    data, ``[host_preferences]``, overrides and direct construction accept
    and refuse the same inputs.

    Raises:
        TypeError: *value* is not a number of *kind*.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        noun = "an integer" if kind is int else "a number"
        msg = f"{name} must be {noun}, got {type(value).__name__}: {value!r}"
        raise TypeError(msg)
    if kind is int and isinstance(value, float):
        if not value.is_integer():
            msg = f"{name} must be an integer, got float: {value!r}"
            raise TypeError(msg)
        return int(value)
    return value


def refuse_non_numbers(
    cls: "type[DataclassInstance]", values: Mapping[str, object]
) -> dict[str, "int | float"]:
    """Run :func:`refuse_non_number` on every numeric field of options class *cls* in *values*.

    Returns the checked fields' values as the rule normalises them (a
    whole-number ``float`` in an ``int`` field becomes an ``int``). A ``None``
    is skipped: whether a field may be unset is its own optionality.
    """
    out: dict[str, int | float] = {}
    for f in fields(cls):
        kind = _numeric_kind(f.type)
        value = values.get(f.name)
        if kind is not None and value is not None:
            out[f.name] = refuse_non_number(value, f.name, kind)
    return out


def _refuse_non_numbers(opts: "DataclassInstance") -> None:
    """Run :func:`refuse_non_numbers` on a built options instance, storing the normalised values."""
    current = {f.name: getattr(opts, f.name) for f in fields(opts)}
    for name, value in refuse_non_numbers(type(opts), current).items():
        setattr(opts, name, value)


def _refuse_shadowing(opts: "DataclassInstance") -> None:
    """Raise if *opts*'s ``extra`` names one of its own fields."""
    cls = type(opts)
    extra = getattr(opts, "extra")  # noqa: B009 — a slots dataclass; the attribute is the field
    shadowed = shadowed_fields(extra, cls)
    if shadowed:
        msg = (
            f"{cls.__name__}.extra sets {shadowed}, which otto sets from its own "
            "field(s) or the host's creds; set those instead — a value has one source"
        )
        raise ValueError(msg)


@final
@dataclass(slots=True, kw_only=True)
class SshOptions:
    """Connection options for asyncssh-backed SSH sessions.

    Covers the common connection knobs as curated fields plus two escape
    hatches (``extra`` and ``post_connect``) that together give access to
    every asyncssh feature.

    Default-constructed ``SshOptions()`` connects on port 22 and checks host
    keys against ``~/.ssh/known_hosts``, keyed by otto host ID (see
    :attr:`known_hosts` and :attr:`verify_host_key`).
    """

    port: int = 22
    """TCP port for the SSH connection."""

    known_hosts: str = "~/.ssh/known_hosts"
    """Path of the OpenSSH-format file otto checks and records host keys in.

    Entries are keyed by otto host ID (``router1 ssh-ed25519 AAAA...``, or
    ``[router1]:2222 ...`` for a non-22 port), never by address. ``~`` is
    expanded against the caller's home directory, by
    :func:`~otto.host.known_hosts.known_hosts_path`, the one place that
    resolves it. ``UserKnownHostsFile``, ``GlobalKnownHostsFile`` and
    ``HostKeyAlias`` in ``~/.ssh/config`` are not read. ``None`` is refused:
    turn checking off with :attr:`verify_host_key` instead."""

    connect_timeout: float | None = None
    """Seconds to wait for the TCP + SSH handshake. ``None`` = asyncssh default."""

    keepalive_interval: float | None = None
    """Seconds between SSH-level keepalives. ``None`` = asyncssh default (disabled)."""

    keepalive_count_max: int | None = None
    """Missed keepalives before asyncssh closes the connection. ``None`` = default."""

    client_keys: list[str] | None = None
    """Private-key paths for public-key auth. ``None`` lets asyncssh auto-discover."""

    client_host_keys: list[str] | None = None
    """Host-key paths for host-based auth."""

    agent_forwarding: bool = False
    """Forward the local SSH agent to the remote side."""

    preferred_auth: str | list[str] | None = None
    """Authentication methods to attempt, in order (e.g. ``'publickey,password'``)."""

    encryption_algs: list[str] | None = None
    """Allowed symmetric ciphers."""

    server_host_key_algs: list[str] | None = None
    """Allowed server host-key algorithms."""

    compression_algs: list[str] | None = None
    """Allowed compression algorithms."""

    kex_algs: list[str] | None = None
    """Allowed key-exchange algorithms, in preference order, by asyncssh name
    (e.g. ``"diffie-hellman-group14-sha1"``). The client's first entry the
    server also supports is what the handshake uses, so a legacy server that
    speaks only SHA-1 groups needs those listed. ``None`` = asyncssh default.
    See "Legacy SSH servers" in :doc:`/configuration/settings` for the full
    ``ssh_options`` TOML shape."""

    mac_algs: list[str] | None = None
    """Allowed MAC algorithms, in preference order (e.g. ``"hmac-sha1"``,
    ``"hmac-md5"``). ``None`` = asyncssh default."""

    local_forwards: list[LocalPortForward] = field(default_factory=list)
    """Local port forwards to set up after the connection is established.
    Applied on the host's own sessions only, never on a tunnel connection
    opened through this host acting as a hop."""

    remote_forwards: list[RemotePortForward] = field(default_factory=list)
    """Remote port forwards to set up after the connection is established.
    Applied on the host's own sessions only, never on a tunnel connection
    opened through this host acting as a hop."""

    socks_forwards: list[SocksForward] = field(default_factory=list)
    """Dynamic SOCKS forwards to set up after the connection is established.
    Applied on the host's own sessions only, never on a tunnel connection
    opened through this host acting as a hop."""

    _reserved_extra: ClassVar[frozenset[str]] = frozenset(
        {"password", "passphrase", "host_key_alias", "client_factory"}
    )
    """``extra`` keys refused by name (see :func:`shadowed_fields`): a password
    comes from the host's creds and a key passphrase from :attr:`passphrase`,
    never from ``extra``, where it would sit raw in a kwargs dict. The
    host-key controls ``host_key_alias`` and ``client_factory`` are otto's
    own: the alias is always the host ID and the check is configured through
    :attr:`known_hosts` (a field, so already refused in ``extra``) and
    :attr:`verify_host_key`, so ``extra`` cannot replace or bypass it."""

    extra: dict[str, Any] = field(default_factory=dict)
    """Arbitrary extra kwargs forwarded directly to ``asyncssh.connect()``.

    Anything kwarg-shaped on asyncssh's connect (``config``, ``proxy_command``,
    ``x509_trusted_certs``, ``gss_host``, etc.) can be set here. A key that
    names a curated field (``port``, ``known_hosts``, ...) is refused when the
    options are built: the field is that value's one source. So is
    ``password`` or ``passphrase``: a secret reaches asyncssh only from the
    host's creds or :attr:`passphrase`, wrapped until the library call. So
    are ``host_key_alias`` and ``client_factory``, which otto sets to check
    host keys by host ID. The call sites spread these
    after their own ``username`` and ``tunnel``, so an ``extra`` key with one
    of those names replaces the login or the hop tunnel (with a warning).

    asyncssh's ``server_host_keys_handler`` gets every key the host proves it
    holds as added (a revoked one as revoked), and none as retained or
    removed: otto judges host keys itself and names no trusted key to
    asyncssh."""

    def __post_init__(self) -> None:
        _refuse_non_numbers(self)
        _refuse_shadowing(self)
        refuse_null_known_hosts(self.known_hosts)
        self.passphrase = as_secret(self.passphrase)

    post_connect: Callable[["SSHClientConnection"], Awaitable[None]] | None = None
    """Optional async hook called with the freshly opened connection,
    after the structured forward lists have been applied. Use for anything
    not expressible as a kwarg or a structured forward — e.g. UNIX-socket
    forwards, X11, custom subsystems."""

    passphrase: SecretStr | None = field(default=None, repr=False)
    """Passphrase that decrypts encrypted ``client_keys``. ``None`` = keys are not encrypted.

    A ``SecretStr`` (a plain ``str`` is wrapped on construction), never shown
    by ``repr()``, and unwrapped only inside the ``asyncssh.connect`` call
    (:func:`~otto.host.connections.ssh_connect`)."""

    verify_host_key: bool = True
    """Check the host's SSH key against :attr:`known_hosts`. ``True`` (the
    default) accepts a host with no entry and records its key, and refuses a
    host whose entry holds a different key. ``False`` turns checking off
    silently: otto neither reads nor writes the file, and logs no warning.
    Set it for the whole project or for one host through the
    ``[host_preferences."<regex>".ssh_options]`` cascade."""

    def _kwargs(self, *, alias: str) -> dict[str, Any]:
        """Build the kwargs dict passed to ``asyncssh.connect()`` for host *alias*.

        *alias* is the otto host ID the host key is checked and recorded
        under. Includes only fields the caller explicitly set, so asyncssh's
        own defaults apply for everything we did not override, and warns when
        ``extra`` overrides the caller's identity kwargs.

        With :attr:`verify_host_key` on, the host-key check goes in as
        asyncssh's ``known_hosts`` callable, ``client_factory`` and
        ``host_key_alias``
        (:meth:`~otto.host.host_key_client.HostKeyCheck.connect_kwargs`):
        asyncssh's own file check would also match the peer address, and a
        tunnelled host's peer address is the hop's, so the :attr:`known_hosts`
        path is never handed to it as-is. With it off, ``known_hosts`` is
        ``None`` and nothing reads or writes the file.
        """
        overridden = sorted(self.extra.keys() & _EXTRA_IDENTITY_OVERRIDE_KEYS)
        if overridden:
            logger.warning(
                f"SshOptions.extra sets {overridden}, silently overriding the caller's own "
                "connect kwarg(s) of the same name (the credential or the hop tunnel)"
            )
        kw: dict[str, Any] = {"port": self.port}
        if self.verify_host_key:
            # Lazy: the check imports asyncssh, which host classes must not load.
            from .host_key_client import HostKeyCheck

            kw.update(HostKeyCheck.for_options(self, alias).connect_kwargs())
        else:
            kw["known_hosts"] = None
        if self.connect_timeout is not None:
            kw["connect_timeout"] = self.connect_timeout
        if self.keepalive_interval is not None:
            kw["keepalive_interval"] = self.keepalive_interval
        if self.keepalive_count_max is not None:
            kw["keepalive_count_max"] = self.keepalive_count_max
        if self.client_keys is not None:
            kw["client_keys"] = self.client_keys
        if self.client_host_keys is not None:
            kw["client_host_keys"] = self.client_host_keys
        if self.passphrase is not None:
            kw["passphrase"] = self.passphrase  # still wrapped: ssh_connect unwraps it
        if self.agent_forwarding:
            kw["agent_forwarding"] = True
        if self.preferred_auth is not None:
            kw["preferred_auth"] = self.preferred_auth
        if self.encryption_algs is not None:
            kw["encryption_algs"] = self.encryption_algs
        if self.server_host_key_algs is not None:
            kw["server_host_key_algs"] = self.server_host_key_algs
        if self.compression_algs is not None:
            kw["compression_algs"] = self.compression_algs
        if self.kex_algs is not None:
            kw["kex_algs"] = self.kex_algs
        if self.mac_algs is not None:
            kw["mac_algs"] = self.mac_algs
        kw.update(self.extra)
        return kw

    async def _apply_post_connect(
        self, conn: "SSHClientConnection", *, check_current: Callable[[], None] = lambda: None
    ) -> None:
        """Apply structured forwards and run the ``post_connect`` hook.

        *check_current* is called before each step and stops them by raising:
        a host closed meanwhile gets no more forwards, and no hook.
        """
        for f in self.local_forwards:
            check_current()
            await conn.forward_local_port(f.listen_host, f.listen_port, f.dest_host, f.dest_port)
        for f in self.remote_forwards:
            check_current()
            await conn.forward_remote_port(f.listen_host, f.listen_port, f.dest_host, f.dest_port)
        for s in self.socks_forwards:
            check_current()
            await conn.forward_socks(s.listen_host, s.listen_port)
        if self.post_connect is not None:
            check_current()
            await self.post_connect(conn)


# ---------------------------------------------------------------------------
# Telnet
# ---------------------------------------------------------------------------


@final
@dataclass(slots=True, kw_only=True)
class TelnetOptions:
    """Connection options for telnetlib3-backed telnet sessions.

    Default-constructed ``TelnetOptions()`` reproduces otto's historical
    behavior: port 23, bytes mode, cols=400, and a 3-second ECHO
    negotiation timeout.
    """

    port: int = 23
    """TCP port for the telnet connection."""

    write_chunk_size: int = 0
    """Split each command write into chunks of at most this many bytes. ``0``
    (default) writes the whole payload in one call — correct for a
    host-terminated telnet shell (x86 + E1000). A positive value paces the
    write so a UART-backed RTOS shell behind a ``-serial telnet:`` bridge
    doesn't overrun its console RX FIFO on a multi-KB ``llext load_hex`` line."""

    write_chunk_delay: float = 0.0
    """Seconds to pause between chunked writes (see :attr:`write_chunk_size`).
    Ignored when ``write_chunk_size`` is 0."""

    cols: int = 400
    """Initial terminal width reported to the remote side. otto historically
    used 400 to avoid line-wrap artifacts in automation output."""

    rows: int = 24
    """Initial terminal height reported to the remote side."""

    encoding: str | bool = False
    """Text encoding. ``False`` = bytes mode (otto default)."""

    connect_timeout: float | None = None
    """Seconds to wait for the telnet TCP handshake. ``None`` = no timeout."""

    echo_negotiation_timeout: float = 3.0
    """Seconds to wait for the remote to honor ``DONT ECHO`` during connect."""

    login_prompt: bytes = b":"
    """Byte delimiter that terminates the login/password prompts. Anything
    ending in a colon matches ``login:``, ``Username:``, ``Password:``, etc."""

    login: bool = True
    """Whether ``connect()`` performs a telnet login (waits for the
    login/password prompts and sends credentials). Set ``False`` for a shell
    with no login step — e.g. a bare-metal/RTOS telnet shell — where waiting
    for a ``login:`` prompt that never arrives would hang the connection."""

    single_client_console: bool = False
    """When True, this connection targets a single-client console — an RTOS
    telnet shell that serves one client at a time (e.g. Zephyr ``shell_telnet``
    reached over a ``-serial telnet:`` bridge). The transport is registered in a
    process-local set so the embedded test teardown can force-release the slot if
    a timed-out test left it half-open (see
    :func:`otto.host.telnet.abort_console_transports`). Unix telnet (multi-session
    telnetd) leaves this False, so it is never registered or aborted.

    Shares its name with
    :attr:`otto.host.command_frame.CommandFrame.single_client_console` — the same
    property declared per-DIALECT, where it selects the readiness-failure wording
    (issue #260). See that attribute for why the two are separate."""

    auto_window_resize: bool = False
    """When True and stdin is a TTY, install a SIGWINCH handler that sends
    a NAWS update on every resize so remote TUIs reflow. Off by default;
    opt in for interactive telnet sessions."""

    accepts_iac_nop: bool = False
    """Whether the program that answers telnet at the far end of this connection
    discards the telnet no-operation command (``IAC NOP``) wherever it stands,
    and gives the device nothing of it. Set ``True`` only for one that does:
    through an ssh hop otto then answers output with that command, which can
    save a command a wait of about 40 ms. With a server that does not discard
    it, typed characters are lost or changed. Without effect on a direct
    connection, and not carried along to another port that a probe finds.
    A console has its own (:attr:`ConsoleOptions.accepts_iac_nop`)."""

    _reserved_extra: ClassVar[frozenset[str]] = frozenset()
    """``extra`` keys refused although no field has the name: none here.

    See :func:`shadowed_fields`."""

    extra: dict[str, Any] = field(default_factory=dict)
    """Extra kwargs forwarded to ``telnetlib3.open_connection()``."""

    def __post_init__(self) -> None:
        _refuse_non_numbers(self)
        _refuse_shadowing(self)

    def _open_kwargs(self) -> dict[str, Any]:
        """Build the kwargs dict passed to ``telnetlib3.open_connection()``."""
        kw: dict[str, Any] = {
            "port": self.port,
            "encoding": self.encoding,
            "cols": self.cols,
            "rows": self.rows,
        }
        if self.connect_timeout is not None:
            kw["connect_timeout"] = self.connect_timeout
        kw.update(self.extra)
        return kw


# ---------------------------------------------------------------------------
# Console
# ---------------------------------------------------------------------------


UNESCAPED_IAC = Limitation(
    kind="device",
    affects="a 0xFF byte in a command's output",
    summary="a 0xFF byte the command writes is lost, and sometimes the bytes after it",
    reason=(
        "In the telnet protocol a 0xFF byte starts a command to the other end, so a server "
        "must send a 0xFF the command wrote as two. This console's server sends it as one, "
        "so otto reads it as the start of a telnet command and loses it, with some of the "
        "bytes after it:\n\n"
        "- before an ordinary byte, only the 0xFF is lost;\n"
        "- two 0xFF arrive as one;\n"
        "- before a byte from 0xF1 to 0xF9, that byte is lost too;\n"
        "- before a byte from 0xFB to 0xFE, that byte and the next are lost;\n"
        "- before 0xFA, all output after it, the prompt included, is lost until a "
        "0xFF 0xF0 arrives, so the command can seem to hang until its timeout.\n\n"
        "When the output must be byte-exact, reach the host over ssh or telnet where it "
        "has one, or serve its console through a telnet server that doubles 0xFF."
    ),
    measured_on=[
        (
            "2026-11-13, BusyBox 1.35.0 guest bb1350, its ttyS1 bridged by QEMU's "
            "`-serial telnet:` on test1:2450: printf 'SA\\377BE' arrives on the wire as "
            "53 41 ff 42 45 (not ff ff), which telnetlib3 5.0.1 reads as 'SABE'; "
            "\\377\\377 arrives as ff ff and reads as one 0xFF; `run` and `exec` of "
            "printf '\\377\\n' answer ''"
        ),
        (
            "2026-11-13, same console: 0x00, 0x0D, 0xFB, 0xFD and 0xFE each arrive intact "
            "between two ASCII bytes"
        ),
        (
            "2026-11-13, replayed through telnetlib3 5.0.1 and otto's reader behind the "
            "captured QEMU greeting (no wire capture): after 'SA', ff 42 reads 'B', ff 00 "
            "reads 0x00, ff f0 reads 0xF0, ff f1 to ff f9 lose both bytes, ff fb to ff fe "
            "lose those and the option byte after them, ff fa 01 42 43 44 ff f0 45 reads only "
            "'E', and ff fa with no ff f0 after it reads nothing more at all"
        ),
    ],
)
"""What a console whose server does not escape 0xFF costs.

See :attr:`ConsoleOptions.escapes_iac`."""


@dataclass(slots=True)
class ConsoleOptions:
    """Connection options for the ``console`` term: a serial console behind a telnet server.

    The console is addressed by the lab host that runs the telnet server
    (``server``) and the port on it (``port``); the device's own ``ip`` and
    ``hop`` play no part. ``dial`` picks how otto reaches that port: ``"ssh"``
    tunnels INTO the server host (through the server's own hop chain, any
    depth) and forwards ``localhost:port`` from there, so a listener bound
    on the server's loopback is reachable; ``"direct"`` connects to
    ``server.ip:port`` through the server's hop chain, for a console
    appliance that has no SSH.

    Prompt patterns default from the host's OS profile
    (:func:`otto.host.os_profile.resolve_console_prompts`); set them here to
    override for one host.
    """

    server: str = ""
    """Lab host ID of the telnet server fronting the console. Required when
    the active term is ``console``."""

    port: int = 0
    """Console port on the server. Required, 1..65535."""

    dial: str = "ssh"
    """``"ssh"`` (tunnel into the server, forward ``localhost:port``) or
    ``"direct"`` (connect to ``server.ip:port`` through the server's hop)."""

    login: bool = True
    """Run the login state machine after connecting. Embedded hosts force
    ``False``: an RTOS shell has no login step."""

    login_prompt: str | None = None
    """Regex matched against the end of the line's output; ``None`` means the
    OS profile's default (``login: ?$`` on unix)."""

    password_prompt: str | None = None
    """Regex for the password prompt; ``None`` means the OS profile's default
    (``[Pp]assword: ?$`` on unix)."""

    login_timeout: float = 10.0
    """Seconds to wait for each prompt after a nudge. Raise it for a device
    whose boot log precedes ``login:``."""

    settle: float = 0.5
    """Quiet window read and discarded right after connect, so stale bytes on
    the line are never classified. Also the pause before a logout: a shell
    that has not shown its next prompt by then stays logged in, and the close
    warns that the login prompt did not return."""

    logout: bool = True
    """On close, send EOF and wait briefly for the login prompt so the next
    client finds the console logged out."""

    write_chunk_size: int = 0
    """As :attr:`TelnetOptions.write_chunk_size`: paced writes for a UART
    whose RX FIFO a multi-KB line would overrun."""

    write_chunk_delay: float = 0.0
    """As :attr:`TelnetOptions.write_chunk_delay`."""

    cols: int = 400
    """Initial terminal width reported to the remote side."""

    rows: int = 24
    """Initial terminal height reported to the remote side."""

    encoding: str | bool = False
    """Text encoding. ``False`` = bytes mode (otto default)."""

    echo_negotiation_timeout: float = 3.0
    """Seconds to wait for the remote to honor ``DONT ECHO`` during connect."""

    escapes_iac: bool = True
    """Whether the console server doubles a 0xFF data byte (``IAC IAC``), as the
    telnet protocol requires. Set ``False`` for a server that does not, such
    as QEMU's ``-serial telnet:`` bridge; such a console declares
    ``UNESCAPED_IAC`` (:attr:`exact_output`)."""

    accepts_iac_nop: bool = field(default=False, kw_only=True)
    """As :attr:`TelnetOptions.accepts_iac_nop`, for the program that answers telnet
    on the console's port: the console server. Neither is read for the other."""

    _reserved_extra: ClassVar[frozenset[str]] = frozenset()
    """``extra`` keys refused although no field has the name: none here.

    See :func:`shadowed_fields`."""

    extra: dict[str, Any] = field(default_factory=dict)
    """Extra kwargs forwarded to ``telnetlib3.open_connection()``."""

    def __post_init__(self) -> None:
        _refuse_non_numbers(self)
        _refuse_shadowing(self)

    declared_limitations: ClassVar[dict[str, Limitation]] = {"escapes_iac": UNESCAPED_IAC}
    """Boolean field name to the limitation a console declares when that field
    is set to the opposite of its default. The command contracts overview lists
    these; :attr:`exact_output` reads them."""

    @classmethod
    def declaring_value(cls, name: str) -> bool:
        """Return the value of :attr:`declared_limitations` field *name* that declares it.

        The opposite of the field's default: the one answer to "is this field
        at the value that declares", read by :attr:`exact_output` and by the
        command contracts overview's "where" text.
        """
        return not _CONSOLE_DEFAULTS[name]

    @property
    def exact_output(self) -> Limitation | None:
        """``None`` when this console carries every byte; else what it cannot carry.

        The one lookup for "is this console limited": the conformance arm and
        the command contracts overview both read :attr:`declared_limitations`
        through it or beside it.

        It returns the FIRST declared field's limitation. With one entry in
        :attr:`declared_limitations` that is all of them; a second entry
        would need this to return every declared limitation, and its callers
        to expect a list.
        """
        for name, limitation in self.declared_limitations.items():
            if getattr(self, name) == self.declaring_value(name):
                return limitation
        return None

    def _open_kwargs(self) -> dict[str, Any]:
        """Build the kwargs dict passed to ``telnetlib3.open_connection()``."""
        kw: dict[str, Any] = {
            "encoding": self.encoding,
            "cols": self.cols,
            "rows": self.rows,
            # telnetlib3's connect_timeout bounds only the TCP connect, never
            # its option-negotiation wait (``connect_maxwait``).
            "connect_timeout": self.login_timeout,
        }
        kw.update(self.extra)
        return kw


_CONSOLE_DEFAULTS: dict[str, Any] = {f.name: f.default for f in fields(ConsoleOptions)}
"""Each :class:`ConsoleOptions` field's default.

:meth:`ConsoleOptions.declaring_value` reads these."""


# ---------------------------------------------------------------------------
# SFTP
# ---------------------------------------------------------------------------


@final
@dataclass(slots=True, kw_only=True)
class SftpOptions:
    """Connection options for asyncssh-backed SFTP clients.

    SFTP rides on the underlying SSH connection, so connection-level
    tuning belongs in ``SshOptions``. These knobs configure the SFTP
    subsystem itself.
    """

    env: dict[str, str] | None = None
    """Environment variables to set in the remote SFTP process."""

    send_env: list[str] | None = None
    """Local env vars to forward to the remote SFTP process."""

    _reserved_extra: ClassVar[frozenset[str]] = frozenset()
    """``extra`` keys refused although no field has the name: none here.

    See :func:`shadowed_fields`."""

    extra: dict[str, Any] = field(default_factory=dict)
    """Extra kwargs forwarded to ``SSHClientConnection.start_sftp_client()``."""

    def __post_init__(self) -> None:
        _refuse_non_numbers(self)
        _refuse_shadowing(self)

    max_concurrent_transfers: int | None = None
    """How many files of one transfer may be in flight at once. ``None`` derives
    a bound that fits a DEFAULT OpenSSH server.

    Each in-flight file is one SSH session on the shared connection, and the
    real ceiling is that host's ``MaxSessions`` (10 unless configured), which
    sshd enforces by REFUSING the excess rather than queueing it. The derived
    default takes only half the usable budget, so a full fan-out still leaves
    the connection room for whatever else the caller runs on it while the
    batch is in flight. Raise it on a host with a raised ``MaxSessions``;
    lower it on one that was lowered. Never forwarded to asyncssh -- it is
    otto's own bound. The arithmetic lives in
    :ref:`the host-options guide <transfer-channel-budget>`."""

    def _kwargs(self) -> dict[str, Any]:
        kw: dict[str, Any] = {}
        if self.env is not None:
            kw["env"] = self.env
        if self.send_env is not None:
            kw["send_env"] = self.send_env
        kw.update(self.extra)
        return kw


# ---------------------------------------------------------------------------
# SCP
# ---------------------------------------------------------------------------


@final
@dataclass(slots=True, kw_only=True)
class ScpOptions:
    """Connection options for ``asyncssh.scp`` file transfers.

    Only protocol-level knobs live here; the SSH connection itself is
    configured via ``SshOptions``.
    """

    preserve: bool = False
    """Preserve mtime/atime/mode on transferred files."""

    recurse: bool = True
    """Recurse into directories."""

    block_size: int = 16384
    """Chunk size for SCP transfers. Larger = faster on fast links, more RAM."""

    _reserved_extra: ClassVar[frozenset[str]] = frozenset()
    """``extra`` keys refused although no field has the name: none here.

    See :func:`shadowed_fields`."""

    extra: dict[str, Any] = field(default_factory=dict)
    """Extra kwargs forwarded to ``asyncssh.scp()``."""

    def __post_init__(self) -> None:
        _refuse_non_numbers(self)
        _refuse_shadowing(self)

    max_concurrent_transfers: int | None = None
    """How many files of one transfer may be in flight at once. ``None`` derives
    a bound that fits a DEFAULT OpenSSH server.

    Each in-flight file is one SSH session on the shared connection, and the
    real ceiling is that host's ``MaxSessions`` (10 unless configured), which
    sshd enforces by REFUSING the excess rather than queueing it. The derived
    default takes only half the usable budget, so a full fan-out still leaves
    the connection room for whatever else the caller runs on it while the
    batch is in flight. Raise it on a host with a raised ``MaxSessions``;
    lower it on one that was lowered. Never forwarded to asyncssh -- it is
    otto's own bound. The arithmetic lives in
    :ref:`the host-options guide <transfer-channel-budget>`."""

    def _kwargs(self) -> dict[str, Any]:
        kw: dict[str, Any] = {
            "preserve": self.preserve,
            "recurse": self.recurse,
            "block_size": self.block_size,
        }
        kw.update(self.extra)
        return kw


# ---------------------------------------------------------------------------
# FTP
# ---------------------------------------------------------------------------


@final
@dataclass(slots=True, kw_only=True)
class FtpOptions:
    """Connection options for aioftp-backed FTP clients.

    Default-constructed ``FtpOptions()`` reproduces otto's historical
    behavior: port 21, UTF-8 encoding, aioftp defaults for everything else.
    """

    port: int = 21
    """TCP port for the FTP control connection."""

    encoding: str = "utf-8"
    """Text encoding for FTP commands and paths."""

    socket_timeout: float | None = None
    """Socket-level read/write timeout."""

    connection_timeout: float | None = None
    """Handshake timeout."""

    path_timeout: float | None = None
    """Timeout for path-level operations (list/stat/etc.)."""

    read_speed_limit: int | None = None
    """Bytes/sec cap on downloads. ``None`` = unlimited."""

    write_speed_limit: int | None = None
    """Bytes/sec cap on uploads. ``None`` = unlimited."""

    ssl: Any = None
    """``ssl.SSLContext``, ``True``, or ``None``. Use an SSLContext for FTPS."""

    passive_commands: tuple[str, ...] = ("epsv", "pasv")
    """Passive-mode commands to attempt, in order."""

    _reserved_extra: ClassVar[frozenset[str]] = frozenset()
    """``extra`` keys refused although no field has the name: none here.

    See :func:`shadowed_fields`."""

    extra: dict[str, Any] = field(default_factory=dict)
    """Extra kwargs forwarded to ``aioftp.Client()``. aioftp also accepts
    arbitrary ``siosocks_asyncio_kwargs`` which can be routed through here."""

    def __post_init__(self) -> None:
        _refuse_non_numbers(self)
        _refuse_shadowing(self)

    def _client_kwargs(self) -> dict[str, Any]:
        """Build the kwargs dict passed to ``aioftp.Client()``.

        Only includes fields the caller explicitly set so aioftp's defaults apply.
        """
        kw: dict[str, Any] = {}
        if self.socket_timeout is not None:
            kw["socket_timeout"] = self.socket_timeout
        if self.connection_timeout is not None:
            kw["connection_timeout"] = self.connection_timeout
        if self.path_timeout is not None:
            kw["path_timeout"] = self.path_timeout
        if self.read_speed_limit is not None:
            kw["read_speed_limit"] = self.read_speed_limit
        if self.write_speed_limit is not None:
            kw["write_speed_limit"] = self.write_speed_limit
        if self.ssl is not None:
            kw["ssl"] = self.ssl
        if self.encoding != "utf-8":
            kw["encoding"] = self.encoding
        if self.passive_commands != ("epsv", "pasv"):
            kw["passive_commands"] = self.passive_commands
        kw.update(self.extra)
        return kw


# ---------------------------------------------------------------------------
# Netcat
# ---------------------------------------------------------------------------


@final
@dataclass(slots=True, kw_only=True)
class NcOptions:
    """Connection options for netcat-based file transfers.

    Bundles all nc-specific knobs that previously lived on ``UnixHost``
    into a single object so that ``NcOptions()`` (with defaults) produces
    the same behavior as the old individual fields.

    **What a GET can fetch:** regular files, and exactly the number of bytes
    the remote ``stat`` reports -- that size is what ends otto's read, since
    the spawn carries no option that ends itself. Symlinks are followed and
    deliver their target. A directory or a device file is refused by name: its
    reported size is not what reading it delivers. procfs and sysfs
    pseudo-files report a size that is not their content either
    (``/proc/version`` reports 0) and nothing in the remote ``stat`` separates
    them from a genuinely empty file, so they are not refused -- they simply
    arrive empty. Use the ``shell`` backend for those.
    """

    exec_name: str = "nc"
    """Netcat executable on both sides (e.g. ``nc``, ``ncat``, ``netcat``).
    The listener is started as ``<exec_name> -l -p PORT`` with no other flag.
    Which netcat implementations the test bed runs, and which strategies work
    with each, is on :doc:`/cli/host/netcat-compatibility`."""

    port: int = 9000
    """Base port for netcat transfers. The ss/netstat/proc port-finding
    strategies scan upward from a random offset above it, so two otto
    processes scanning one host at once rarely choose the same port."""

    port_strategy: "NcPortStrategy" = "auto"
    """Strategy for finding free ports on the remote host. ``'auto'``
    probes ss → netstat → python → proc and caches the first that works."""

    port_cmd: str | None = None
    """Shell command that prints a free port to stdout. Only used when
    ``port_strategy == 'custom'``."""

    listener_check: "NcListenerCheck" = "auto"
    """Strategy for verifying that a remote ``nc`` listener is ready
    before sending data. ``'auto'`` probes ss → netstat → proc."""

    listener_cmd: str | None = None
    """Shell command (using ``{port}`` as placeholder) that exits 0 when
    a port is listening. Only used when ``listener_check == 'custom'``."""

    listener_timeout: float = 30.0
    """Ceiling on otto's wait for a remote ``nc -l`` listener to exit after a
    transfer ends. Do NOT read it as a bound on the remote listener itself.

    An earlier version of this docstring claimed ``-w`` made the listener
    "self-terminate" and thereby bounded the orphaned-listener hang. That is
    false on OpenBSD netcat, the distro default, whose manual says: "The -w
    flag has no effect on the -l option, i.e. nc will listen forever for a
    connection, with or without the -w flag." The claim went unchecked long
    enough to strand listeners on a lab host for over three days apiece, each
    holding its port so the next transfer's port scan started one higher.

    So a listener whose client never arrives is ended by otto reaping it
    (``_cancel_and_reap`` on every error path in ``transfer/nc.py``) and by the
    remote ``timeout`` prefix, not by netcat giving up. ``-w`` is banished from
    the listener spellings rather than kept as a free bonus: measured
    2026-08-25, what it actually bounds is the idle time of an ACCEPTED
    connection, killing a stalled transfer with rc 0 and a partial file on five
    of six userlands — a truncation that reports success.

    What this value genuinely caps is otto's own post-transfer wait; a transfer
    whose connection is established is unaffected."""

    max_concurrent_transfers: int | None = None
    """How many files of one bulk transfer may be in flight at once. ``None``
    derives a bound that fits a DEFAULT OpenSSH server.

    Set this when the remote sshd is not default. Each in-flight nc transfer
    holds an SSH exec channel for the life of its remote ``nc -l`` listener and
    its readiness poll opens another, so the real ceiling is that host's
    ``MaxSessions`` (10 unless configured) — which sshd enforces by REFUSING the
    excess channels, not by queueing them. A host with a raised ``MaxSessions``
    can transfer wider; one with a lowered ``MaxSessions`` must go narrower or
    it loses files to ``open failed``. otto cannot read the server's setting, so
    the default is derived from the OpenSSH default."""

    def __post_init__(self) -> None:
        _refuse_non_numbers(self)


# ---------------------------------------------------------------------------
# TFTP
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class TftpOptions:
    """Connection options for TFTP file transfer to an embedded host.

    **Reserved.** TFTP is the deferred ``tftp`` embedded-transfer backend — a
    faster alternative to console ``fs`` transfer for targets whose firmware
    has a TFTP client. The backend itself is not yet implemented
    (:class:`~otto.host.transfer.EmbeddedFileTransfer` raises
    :class:`NotImplementedError` for ``tftp``); this dataclass exists so lab
    data and the host API can name the option table now, without a later
    breaking change when the backend lands.
    """

    port: int = 69
    """UDP port of the TFTP server."""

    server_ip: str | None = None
    """IP address otto's TFTP server binds to and the target transfers
    against. ``None`` auto-detects the local IP, as the netcat path does."""

    block_size: int = 512
    """TFTP block size (RFC 2348 ``blksize`` option). 512 is the protocol
    default; larger blocks reduce round-trips on a reliable link."""

    timeout: float = 5.0
    """Per-block retransmit timeout, in seconds."""

    def __post_init__(self) -> None:
        _refuse_non_numbers(self)


@final
@dataclass(slots=True, kw_only=True)
class SnmpOptions:
    """Per-host SNMP polling config — the acquisition half of SNMP monitoring.

    Declared in lab data as a host's ``snmp`` block; carries only *what to poll*
    and *how to reach the agent*. Presentation for each OID (chart/unit/scale)
    lives in the monitor module's descriptor registry, never here. The monitor
    factory turns this into a live
    :class:`~otto.monitor.snmp.SnmpClient` + :class:`~otto.monitor.snmp.SnmpSource`.

    A host carrying an ``snmp`` block is monitored over SNMP instead of by
    running shell commands — the way otto reaches an embedded target's metrics
    without contending for its single shell session. It is not embedded-only; a
    Unix host may declare one too.
    """

    oids: tuple[str, ...] = ()
    """OIDs to GET each tick (e.g. ``("1.3.6.1.2.1.1.3.0", ...)``)."""

    community: str = "public"
    """SNMP v2c community string."""

    port: int = 161
    """UDP port of the agent (or of a relay standing in for it)."""

    version: str = "2c"
    """SNMP version — ``"2c"`` (default) or ``"1"``."""

    address: str | None = None
    """Address otto sends SNMP to. ``None`` (the default) means use the host's
    own ``ip``; set it when the agent is reached at a different address than the
    host's primary interface — e.g. a relay endpoint, or a named netdev key
    from the host's ``interfaces`` map (now ``Interface`` objects — see
    ``todo/multi_interface_hosts.md``), resolved via
    :meth:`~otto.host.remote_host.RemoteHost.address_for`."""

    def __post_init__(self) -> None:
        _refuse_non_numbers(self)


# ---------------------------------------------------------------------------
# Userland
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class UserlandOptions:
    """Declared answers about a host's userland; ``None`` means probe it.

    These are properties of the DEVICE, not of otto's connection to it, and
    they are deliberately not named ``busybox_*``: the ``timeout`` convention
    probe that motivated them already rescues a non-BusyBox class (Alpine
    <= 3.8, OpenWrt <= 18.06, which pair an old BusyBox userland with a real
    netcat). Scoping them to a BusyBox host type would exclude the hosts that
    already benefit.
    """

    elevation: str | None = None
    """``"sudo"``, ``"su"``, ``"none"``, or ``None`` to probe."""

    sudo_form: str | None = None
    """How an ``exec(sudo=True)`` typed into a shell session (a pooled shell or a
    console) elevates under sudo: ``"shell"``, ``"validate"``, or ``None`` to
    probe. A declared value holds for every login on the host.

    ``"shell"`` is one sudo call that runs the whole command string in the
    login's shell (``"${SHELL:-/bin/sh}" -c``), so it needs that shell allowed
    by the host's sudoers. ``"validate"``
    is two calls, ``sudo -S -v`` on the password then ``sudo -n <cmd>``: sudo
    receives the command itself, so only its first simple command is elevated,
    and the host's sudo must keep its timestamp between the two calls
    (``timestamp_timeout=0`` refuses it). Unset, each login's first such
    ``exec`` asks ``sudo -l "$SHELL"`` once, as that login: ``"shell"`` on a
    yes, ``"validate"`` on a no while sudo holds a timestamp, nothing settled
    otherwise; see
    :meth:`~otto.host.userland.Userland.resolve_sudo_form`.
    ``run(sudo=True)`` does not read it. Ignored unless :attr:`elevation`
    resolves ``"sudo"``."""

    # Measured in docs/superpowers/specs/2026-08-11-busybox-host-support-design.md
    base64_flag: str | None = None
    """Decode spelling (``"-d"`` / ``"--decode"``), ``"absent"``, or None.

    Measured against real BusyBox binaries (the BusyBox host-support spec):
    ``base64 --decode`` is rejected by every BusyBox build tested (1.16.1
    through 1.35.0, and the Ubuntu 1.36.1 system build); only ``-d`` works
    there. ``--decode`` stays a valid member because GNU coreutils hosts
    accept it — this spec covers all unix hosts, not just BusyBox.
    ``base64`` itself is absent entirely on 1.16.1, which is why
    ``"absent"`` is a member and not an error."""

    # Measured in docs/superpowers/specs/2026-08-11-busybox-host-support-design.md
    stat_size: str | None = None
    """``"stat"``, ``"wc"``, ``"absent"``, or ``None`` to probe.

    Measured against real BusyBox binaries (the BusyBox host-support spec):
    ``"stat"`` means ``stat -c %s`` specifically — ``stat --format=%s`` is
    rejected by every BusyBox build tested. ``wc -c < FILE`` works
    everywhere as the fallback."""

    # Measured in docs/superpowers/specs/2026-08-11-busybox-host-support-design.md
    checksum: str | None = None
    """``"md5sum"``, ``"absent"``, or ``None`` to probe.

    Measured against real BusyBox binaries (the BusyBox host-support spec):
    ``md5sum`` is present on every BusyBox build tested, 1.16.1 included, so
    ``"absent"`` is unhit by the matrix today but stays a real member for a
    minimal userland the matrix does not cover. Consumed by
    :class:`~otto.host.transfer.shell.ShellFileTransfer` to verify a PUT or
    GET landed intact: ``md5sum`` on both sides when present, a byte-size
    comparison via :attr:`stat_size` otherwise."""

    # Measured in docs/superpowers/specs/2026-08-11-busybox-host-support-design.md
    timeout_style: str | None = None
    """``"coreutils"``, ``"dash-t"``, ``"absent"``, or ``None`` to probe.

    Measured against real BusyBox binaries (the BusyBox host-support spec):
    ``-t SECS PROG`` works up to BusyBox 1.28.1; bare ``SECS PROG`` (the
    coreutils spelling) works from 1.31.0. The two spellings are mutually
    exclusive on every build tested."""

    applet_base64: str | None = None
    """``"present"``, ``"absent"``, or ``None`` to probe. Read via
    :meth:`~otto.host.userland.Userland.has_applet`.

    One of the ``applet_*`` fields, whose names are the closed list
    :data:`~otto.host.userland.PROBED_APPLETS`. They are FIXED FIELDS rather
    than one ``dict`` for two reasons, and both are about a declaration that
    silently does nothing. A field name is checked by the dataclass here and by
    ``extra='forbid'`` on
    :class:`~otto.host.option_specs.UserlandOptionsSpec`, so ``applet_scpp`` fails
    at both boundaries — a dict of names could only be checked by a validator
    the runtime dataclass has no way to run. And a field can be declared ONE AT
    A TIME: ``resolve()`` asks the device only about the applets left
    undeclared, which a part-filled dict could not express without being read
    as a complete answer.

    Measured on the five matrix artifacts, 2026-08-14, in a BusyBox-only chroot:
    ``base64`` is absent on 1.16.1 and present on 1.21.1 and later — the
    transition the ``shell`` transfer backend's codec choice turns on."""

    applet_nc: str | None = None
    """``"present"``, ``"absent"``, or ``None`` to probe.

    Present on all five matrix artifacts (2026-08-14). Presence is NOT the
    ``nc`` transfer question — a real netcat installed alongside is reached via
    :attr:`NcOptions.exec_name`, which may name a binary this list does not
    carry, so what is measured here is the name ``nc`` and not the binary the
    backend execs. This field stays a presence answer with no consumer. See
    :data:`~otto.host.userland.PROBED_APPLETS`."""

    applet_poweroff: str | None = None
    """``"present"``, ``"absent"``, or ``None`` to probe.

    Present on all five matrix artifacts (2026-08-14) — the BusyBox spelling of
    :attr:`applet_shutdown`, and what
    :func:`~otto.host.unix_host.shutdown_command` emits when this pair says the
    device has this one and not that one."""

    applet_scp: str | None = None
    """``"present"``, ``"absent"``, or ``None`` to probe.

    Absent on all five matrix artifacts (2026-08-14): the legacy ``scp``
    protocol execs a remote binary by that name."""

    applet_shutdown: str | None = None
    """``"present"``, ``"absent"``, or ``None`` to probe.

    Absent on all five matrix artifacts (2026-08-14), which is why
    ``Host.shutdown()``'s ``shutdown -h now`` is a recorded gap;
    :attr:`applet_poweroff` is the spelling those devices have.
    :func:`~otto.host.unix_host.shutdown_command` reads this one FIRST, so
    declaring it ``"present"`` on a host that has both keeps the GNU spelling
    and declaring it ``"absent"`` moves that host to ``poweroff`` without a
    probe."""

    applet_uudecode: str | None = None
    """``"present"``, ``"absent"``, or ``None`` to probe.

    Present on all five matrix artifacts (2026-08-14), 1.16.1 included — the
    measured fallback codec for the one row with no ``base64``. Listed
    separately from :attr:`applet_uuencode` because a build may compile out
    either half and a transfer needs both directions."""

    applet_uuencode: str | None = None
    """``"present"``, ``"absent"``, or ``None`` to probe.

    Present on all five matrix artifacts (2026-08-14). See
    :attr:`applet_uudecode`."""

    version: str | None = None
    """Userland version, for documentation and profile selection ONLY.

    Never gates behaviour. BusyBox applets can be compiled out and ``sh`` may
    be ash or hush, so the version number cannot answer a behavioural question
    — only the device can.
    """


# ---------------------------------------------------------------------------
# Reboot
# ---------------------------------------------------------------------------


def _validate_timeout(timeout: float, name: str = "timeout") -> float:
    """Reject timeout values ``asyncio.wait_for`` would silently misinterpret.

    Annotations are not enforced at runtime, so this guards the public entry
    points against callers a type checker never sees. ``float("inf")`` is
    allowed — it is the supported spelling for an unbounded command. *name*
    is the field or argument the message blames.
    """
    refuse_non_number(timeout, name)
    if math.isnan(timeout):
        raise ValueError(f"{name} must not be NaN")
    if timeout < 0:
        raise ValueError(f"{name} must be >= 0, got {timeout!r}")
    return float(timeout)


DEFAULT_RELEASE_QUIET: float = 0.5
"""The ``release_quiet`` of a remote host whose class, profile and entry set none, in seconds."""


def validate_release_quiet(value: object) -> float:
    """Return *value* as a host's ``release_quiet``: a finite number of seconds above 0.

    The one rule for the field. The lab spec runs it on an entry's value, and
    every remote host on the value it was built with.

    Raises:
        TypeError: *value* is not a number.
        ValueError: *value* is not finite, or not above 0.
    """
    seconds = _validate_timeout(refuse_non_number(value, "release_quiet"), "release_quiet")
    if math.isinf(seconds) or seconds == 0:
        raise ValueError(f"release_quiet must be a finite number above 0, got {value!r}")
    return seconds


@final
@dataclass(slots=True, kw_only=True)
class RebootOptions:
    """Bounds for ``reboot(wait=True)``'s down, up and recovery phases.

    Declared in lab data as a host's ``[reboot_options]`` table. ``__post_init__``
    is the one place the bounds policy lives; the boundary spec
    (:class:`~otto.host.option_specs.RebootOptionsSpec`) runs it rather than
    restating it.
    """

    timeout: float = 600.0
    """The whole wait, in seconds (``> 0`` and finite)."""

    down_timeout: float = 120.0
    """How long to wait for the host to go down, in seconds (``>= 0`` and finite).
    ``0`` skips the down phase."""

    poll_interval: float = 2.0
    """Pause between probes, in seconds (``>= 0`` and finite)."""

    def __post_init__(self) -> None:
        _refuse_non_numbers(self)
        for name in ("timeout", "down_timeout", "poll_interval"):
            value = _validate_timeout(getattr(self, name), name)
            if math.isinf(value):
                raise ValueError(f"{name} must be finite, got {value!r}")
        if self.timeout <= 0:
            raise ValueError(f"timeout must be > 0, got {self.timeout!r}")
