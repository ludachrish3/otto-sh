"""The login tier: a real login per (protocol, port), on a copy that owns its transports.

:func:`~otto.host.os_profile.copy_host` (``dataclasses.replace``, keeping the
host's resolved profile) re-runs ``__post_init__``, so the copy has its own
ConnectionManager and SessionManager and the surveyed host's sessions are
untouched (the seam ``otto host --term`` already relies on). One attempt per
pair; the copy is closed afterwards whatever happened -- including when the
survey's budget CANCELS the attempt mid-login; every failure shape is
classified, and nothing is retried.
"""

import asyncio
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, TypeVar

from ...logger.mode import LogMode
from ...models.base import Cred, cred_identity
from ..connections import teardown_step
from ..construction import _effective_default
from ..errors import HostKeyRefusedError
from ..login_proxy import LoginProxyError, cred_for, default_login
from ..os_profile import copy_host
from ..transport import HopTransportTornDownError
from .verdict import State

if TYPE_CHECKING:
    from collections.abc import Mapping

    from ..host import BaseHost
    from ..options import FtpOptions, SshOptions, TelnetOptions
    from ..remote_host import RemoteHost
    from ..unix_host import UnixHost

_CAUSE_DEPTH = 4
"""How far down ``__cause__``/``__context__`` a classification looks.

A wire failure is often re-raised by the host layer -- and several of otto's
own errors are ``OSError`` subclasses (``SessionSetupError`` is ``OttoError,
ConnectionError``), so reading only the outermost exception would fold a
refused password into the unroutable-host arm.
"""


NOOP_OPTION = "accepts_iac_nop"

SERVER_FIELDS = ("server", "port", "dial")
"""The option fields that say which telnet server a connection reaches."""

OF_THE_DECLARED_PORT = (NOOP_OPTION,)
"""The option fields that say what the program at the declared port can take.

A server found at another port is another program until it was measured, so
the pin that moves the port turns each off (``otto.host.survey.report.menu_pin``).
An attempt dials with each off at any port (:func:`on_port`)."""

_Options = TypeVar("_Options", "SshOptions", "TelnetOptions", "FtpOptions")


def on_port(options: _Options, port: int) -> _Options:
    """Return *options* for an attempt at *port*, with :data:`OF_THE_DECLARED_PORT` off.

    Also at the declared port: an attempt measures, and a wrong value would spoil it.
    """
    off = {name: False for name in OF_THE_DECLARED_PORT if hasattr(options, name)}
    return replace(options, port=port, **off)


def ordinary_options(host: object, key: str) -> dict[str, Any]:
    """Return *host*'s :data:`SERVER_FIELDS` and :data:`OF_THE_DECLARED_PORT` in table *key*.

    As an ordinary run of the host has them: its lab entry with the OS profile,
    and the products' ``[host_preferences]`` over that, without what this
    run's own code put over both (``get_host(..., telnet_options=...)``).
    """
    spec = getattr(getattr(host, "lab_entry", None), "preferred_spec", None)
    if spec is None:
        table = getattr(host, key, None)
    else:
        table = _effective_default(spec, type(host), key, call_factory=True)
    names = (*SERVER_FIELDS, *OF_THE_DECLARED_PORT)
    return {name: getattr(table, name) for name in names if hasattr(table, name)}


def on_at_the_declared_port(host: object, key: str) -> list[str]:
    """Return which of :data:`OF_THE_DECLARED_PORT` an ordinary run has on in *host*'s table *key*.

    Also one that its lab entry or OS profile has on and a product's preference
    hides: the entry is also read where that product is not loaded.
    """
    table = getattr(getattr(getattr(host, "lab_entry", None), "spec", None), key, None)
    usual = ordinary_options(host, key)
    return [n for n in OF_THE_DECLARED_PORT if usual.get(n) or getattr(table, n, False)]


def preferred_options(host: object, key: str) -> "Mapping[str, Any]":
    """Return what products' ``[host_preferences]`` set in table *key*: they win over the entry."""
    return getattr(getattr(host, "lab_entry", None), "option_preferences", {}).get(key, {})


def kept_on_by_a_preference(host: object, key: str) -> bool:
    """Whether a product's preference has :data:`NOOP_OPTION` on in *host*'s table *key*."""
    return NOOP_OPTION in preferred_options(host, key) and ordinary_options(host, key)[NOOP_OPTION]


def turned_in_the_product(host: object, key: str, *, on: bool) -> str:
    """Say that a product decides :data:`NOOP_OPTION` in *host*'s table *key*, so to turn it there.

    No setting to paste: several products can set it, each for many hosts.
    """
    preferred = preferred_options(host, key)
    names = " and ".join(n for n in (*SERVER_FIELDS, NOOP_OPTION) if n in preferred)
    turn = "on there for this host only (other hosts need a measurement of their own)"
    return (
        f"a product's [host_preferences] sets {names} for this host and wins over the lab entry: "
        f"turn {NOOP_OPTION} {turn if on else 'off there'}, beside the port it is for, then run "
        "probe again without overrides, which shows what otto then uses"
    )


@dataclass(frozen=True, slots=True)
class LoginOutcome:
    """What one login attempt against one (protocol, port) established."""

    state: State
    detail: str
    terminal_mapping: "str | None" = None
    """How the shell session it opened maps line endings (see
    :mod:`otto.host.terminal_mapping`); ``None`` when no shell session opened."""
    login: "str | None" = None
    """The login the attempt authenticated as (:func:`_cred_used`); ``None`` when unknown."""


def _front_loaded(host: "UnixHost", protocol: str, login: str | None) -> list[Cred]:
    """*host*'s creds with *login*'s entry first, so it is the one the protocol picks."""
    if login is None:
        return list(host.creds)
    cred = cred_for(host.creds, login, protocol)
    if cred is None:
        msg = f"{host.name}: no cred for login {login!r}"
        raise LoginProxyError(msg)
    return [cred, *[c for c in host.creds if c is not cred]]


def host_copy_on_port(
    host: "UnixHost", protocol: str, port: int, *, login: str | None
) -> "UnixHost":
    """Build a copy of *host* that reaches *protocol* on *port*, with *login*'s cred first."""
    creds = _front_loaded(host, protocol, login)
    if protocol == "ssh":
        return copy_host(
            host,
            term="ssh",
            valid_terms=["ssh"],
            creds=creds,
            ssh_options=on_port(host.ssh_options, port),
        )
    if protocol == "telnet":
        return copy_host(
            host,
            term="telnet",
            valid_terms=["telnet"],
            creds=creds,
            telnet_options=on_port(host.telnet_options, port),
        )
    if protocol == "ftp":
        return copy_host(
            host,
            transfer="ftp",
            valid_transfers=["ftp"],
            creds=creds,
            ftp_options=on_port(host.ftp_options, port),
        )
    msg = f"no login tier for {protocol!r}"
    raise ValueError(msg)


def _raised_by_asyncssh(exc: BaseException) -> bool:
    """Whether *exc* (or anything in its MRO) is one of asyncssh's own exception classes.

    Walks ``type(exc).__mro__`` rather than reading ``type(exc).__module__``
    alone, so a subclass defined elsewhere (a local test double, otto's own
    code) still counts as long as it inherits an asyncssh class -- otto never
    defines one, but the check should not assume that. Compares only the
    TOP-LEVEL package (the part before the first dot): asyncssh's own
    exception classes live in submodules (``asyncssh.misc``, not the package
    root), and this must recognise all of them without naming each one.

    This branches on the exception's own lineage, never on import state --
    ``exc`` already proves whether asyncssh raised it, so there is nothing to
    probe in ``sys.modules``.
    """
    return any(cls.__module__.split(".", 1)[0] == "asyncssh" for cls in type(exc).__mro__)


def _named_ssh_failure(exc: BaseException, *, who: str) -> "LoginOutcome | None":
    """Return the verdict for one of the two asyncssh-specific shapes, else None.

    Only called once :func:`_raised_by_asyncssh` has already confirmed *exc*
    came from asyncssh, so the module is certainly loaded and this import
    costs nothing beyond the attribute lookups below.
    """
    from .._asyncssh import asyncssh

    if isinstance(exc, asyncssh.PermissionDenied):
        return LoginOutcome("login-failed", f"{who}: permission denied")
    if isinstance(exc, asyncssh.ChannelOpenError):
        # A hopped candidate never reaches a socket of otto's: the connect is a
        # direct-tcpip forward the HOP performs, and a dead port comes back as
        # the hop refusing to open the channel. The open code carries what the
        # refused connect would have raised locally, so read it rather than
        # letting a closed port fall to the catch-all and read login-failed.
        if exc.code == asyncssh.OPEN_CONNECT_FAILED:
            return LoginOutcome("closed", "connection refused (via hop)")
        if exc.code == asyncssh.OPEN_ADMINISTRATIVELY_PROHIBITED:
            return LoginOutcome("not-checkable", f"hop forbids port forwarding: {exc.reason}")
        # asyncssh's ``reason`` IS its ``str``, so both can be empty; a
        # not-checkable with no reason states nothing.
        return LoginOutcome("not-checkable", exc.reason or f"channel open failed (code {exc.code})")
    return None


def _named_failure(exc: BaseException, *, who: str) -> "LoginOutcome | None":
    """Return the verdict for a failure shape otto recognises by type, else None.

    SSH shapes are recognised only on an exception asyncssh itself raised
    (:func:`_raised_by_asyncssh`), so a non-SSH failure never imports
    asyncssh just to be classified.
    """
    if _raised_by_asyncssh(exc):
        named = _named_ssh_failure(exc, who=who)
        if named is not None:
            return named
    if isinstance(exc, HostKeyRefusedError):
        # The refusal's own message, the one run, test and the host verbs
        # show: it names the host, the file and the forget-key fix.
        return LoginOutcome("login-failed", f"{who}: {exc}")
    if isinstance(exc, LoginProxyError):
        return LoginOutcome("login-failed", f"{who}: {exc}")
    if isinstance(exc, HopTransportTornDownError):
        # otto closed the connections itself: nothing was learned of the service.
        return LoginOutcome("not-checkable", str(exc))
    if isinstance(exc, ConnectionRefusedError):
        return LoginOutcome("closed", "connection refused")
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
        return LoginOutcome("timeout", "no session within the login budget")
    return None


def _chain(exc: BaseException) -> "list[BaseException]":
    """*exc* and up to :data:`_CAUSE_DEPTH` of its causes/contexts, outermost first."""
    seen: list[BaseException] = []
    current: BaseException | None = exc
    while current is not None and len(seen) < _CAUSE_DEPTH:
        if any(current is held for held in seen):
            break
        seen.append(current)
        context = None if current.__suppress_context__ else current.__context__
        current = current.__cause__ or context
    return seen


def classify_login_error(exc: BaseException, *, who: str) -> LoginOutcome:
    """Name what the wire said, without folding one failure into another.

    The recognised shapes are looked for down the cause/context chain, because
    the host layer re-raises them: a ``PermissionDenied`` wrapped in a
    ``SessionSetupError`` is still a refused password, not an unreachable
    host.

    Nothing recognised leaves the outermost exception to speak, and there the
    ``ConnectionError`` family is split off ahead of the generic ``OSError``
    arm. It has to be: a transport that connected and then never reached a
    prompt is raised as a bare builtin ``ConnectionError`` ("shell never
    became ready after open ... the login never completed (e.g. bad
    credentials)"), which is the single most common telnet credential
    failure, and an ``OSError`` arm that swallowed it would report the
    survey's most important row as ``not-checkable`` -- a state the drift
    table and the pin both discard. A ``ConnectionError`` means the service
    answered and the login did not complete; only an ``OSError`` outside that
    family is a wire condition otto cannot judge.
    """
    for link in _chain(exc):
        named = _named_failure(link, who=who)
        if named is not None:
            return named
    if isinstance(exc, ConnectionError):
        return LoginOutcome("login-failed", f"{who}: {exc}")
    if isinstance(exc, OSError):
        return LoginOutcome("not-checkable", f"{type(exc).__name__}: {exc}")
    return LoginOutcome("login-failed", f"{who}: {type(exc).__name__}: {exc}")


def _no_cred(host: "UnixHost", protocol: str) -> bool:
    """Whether NO entry in *host*'s creds applies to *protocol*."""
    return not default_login(host.creds, protocol)


def _cred_used(copy: "UnixHost", protocol: str, *, login: str | None) -> "Cred | None":
    """Return the cred the attempt authenticates as: *login*'s, else the transport's pick.

    An operator override is the login that was ASKED for. The two differ
    whenever the cred is proxied: ``transport_cred_for`` resolves the
    via-chain to its directly-loginable end, so ``--user root`` on a
    ``root``-via-``admin`` cred would otherwise name ``admin`` -- a login the
    operator never named.
    """
    if login is not None:
        return cred_for(copy.creds, login, protocol)
    return copy.connections.transport_cred_for(protocol=protocol)


def _who(cred: "Cred | None", *, login: str | None) -> str:
    """Name *cred*'s identity in the form errors print it.

    The marker is what tells a reader whether otto picked this login (the
    lab's cred order) or the operator forced it (*login*).
    """
    if cred is None:
        return "login ''"
    marker = " (--user)" if login is not None else ""
    return f"login {cred_identity(cred.login, cred.protocols)!r}{marker}"


async def _close_on_cancel(
    copy: "UnixHost | RemoteHost", name: str, step: str, cancelled: asyncio.CancelledError
) -> None:
    """Close *copy* so the close survives the cancellation that is propagating.

    The survey's OUTER bound (`engine._bounded`) grants each attempt
    ``min(timeout, remaining budget)``, so whenever the remaining budget is
    shorter than the login timeout -- a slow inventory, several discovered
    ports -- the outer ``wait_for`` fires first and cancels the attempt mid
    ``copy.run`` / ``copy.connections.ftp()`` / ``copy.connections.telnet()``.
    ``CancelledError`` is not an ``Exception``, so the ordinary close below
    was never reached and the copy's fresh ConnectionManager -- holding a
    possibly-established ssh/telnet/ftp transport to the TARGET -- was
    dropped unreferenced: a half-logged-in session left hanging on the
    device (the spec's lockout hygiene), and an "unclosed transport"
    ResourceWarning that this codebase's ``filterwarnings = error`` turns into a
    hard failure.

    :func:`otto.lifecycle.compensate` is the house answer (``teardown_step``'s
    own docstring names it): it HOLDS a further cancellation under a shield
    until the close finishes, then re-raises it. The awaited close therefore
    never sits in a bare ``finally`` -- the architecture gate's rule -- and
    the caller's cancellation still wins. *cancelled* is the cancellation the
    caller caught, passed as ``held=``: the teardown deadline is armed at
    entry, so a close that never returns is abandoned at it rather than held
    until a further cancellation, and *cancelled* is the one re-raised.

    Imported here, not at module scope: ``otto.lifecycle`` is only needed once
    a compensating action actually runs, and a top-level import drags it onto
    every CLI ``--help`` path (import-budget guard).
    """
    from ...lifecycle import compensate

    with teardown_step(name, step):
        await compensate(copy.close(), what=f"{name}: {step}", held=cancelled)


async def session_login(
    host: "BaseHost", *, who: str, timeout: float, login: "str | None" = None
) -> LoginOutcome:
    """Open *host*'s session with a no-op, bounded by *timeout*; classify it as *who*'s login.

    The one login check behind the host's own session and every port copy.
    *login* is the login *who* names, carried on the outcome. A cancellation
    propagates, for the caller to tear down what it opened.
    """
    try:
        await asyncio.wait_for(host.run("true", timeout=timeout, log=LogMode.NEVER), timeout)
    except Exception as exc:  # noqa: BLE001 — every wire failure becomes a classified verdict
        return replace(classify_login_error(exc, who=who), login=login)
    return LoginOutcome(
        "supported",
        f"{who}: session opened",
        terminal_mapping=host.terminal_mapping,
        login=login,
    )


async def attempt_term_login(
    host: "UnixHost", protocol: str, port: int, *, login: str | None, timeout: float
) -> LoginOutcome:
    """Open a session over *protocol* on *port* once; report what happened."""
    if _no_cred(host, protocol):
        return LoginOutcome("not-checkable", f"no cred applies to {protocol}")
    try:
        copy = host_copy_on_port(host, protocol, port, login=login)
    except LoginProxyError as exc:
        return LoginOutcome("not-checkable", str(exc))
    cred = _cred_used(copy, protocol, login=login)
    who = _who(cred, login=login)
    try:
        outcome = await session_login(
            copy, who=who, timeout=timeout, login=None if cred is None else cred.login
        )
    except asyncio.CancelledError as cancelled:
        await _close_on_cancel(copy, host.name, "survey login close", cancelled)
        raise
    with teardown_step(host.name, "survey login close"):
        await copy.close()
    return outcome


async def attempt_ftp_login(
    host: "UnixHost", port: int, *, login: str | None, timeout: float
) -> LoginOutcome:
    """One ftp control-channel login on *port*; report what happened."""
    if _no_cred(host, "ftp"):
        return LoginOutcome("not-checkable", "no cred applies to ftp")
    try:
        copy = host_copy_on_port(host, "ftp", port, login=login)
    except LoginProxyError as exc:
        return LoginOutcome("not-checkable", str(exc))
    cred = _cred_used(copy, "ftp", login=login)
    who = _who(cred, login=login)
    try:
        await asyncio.wait_for(copy.connections.ftp(), timeout)
        outcome = LoginOutcome("supported", f"{who}: 230 logged in")
    except asyncio.CancelledError as cancelled:
        await _close_on_cancel(copy, host.name, "survey login close", cancelled)
        raise
    except Exception as exc:  # noqa: BLE001 — every wire failure becomes a classified verdict
        outcome = classify_login_error(exc, who=who)
    with teardown_step(host.name, "survey login close"):
        await copy.close()
    return replace(outcome, login=None if cred is None else cred.login)


async def attempt_console_open(host: "RemoteHost", port: int, *, timeout: float) -> LoginOutcome:
    """Open the embedded console on *port* once, on a copy; report what happened."""
    copy = copy_host(host, telnet_options=on_port(host.telnet_options, port))
    try:
        await asyncio.wait_for(copy.connections.telnet(), timeout)
        outcome = LoginOutcome("supported", "console connected")
    except asyncio.CancelledError as cancelled:
        await _close_on_cancel(copy, host.name, "survey console close", cancelled)
        raise
    except Exception as exc:  # noqa: BLE001 — every wire failure becomes a classified verdict
        outcome = classify_login_error(exc, who="console")
    with teardown_step(host.name, "survey console close"):
        await copy.close()
    return outcome
