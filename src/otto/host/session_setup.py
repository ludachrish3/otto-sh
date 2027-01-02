"""Session setup hooks: registered code between the landing shell and hand-over.

A host entry may name a **session setup**: an async callable that runs once
on every shell session otto opens, after the landing handshake and after
every login-proxy hop, with a real :class:`~otto.host.session.HostSession` in
hand. It can ``run()`` framed commands in the landing dialect, ``send`` /
``expect`` raw bytes to manoeuvre into an application, attach an
:class:`~otto.host.app_shell.AppShell`, and finally enter the host's
``command_frame`` — or leave that to otto, which enters it unconditionally
after the hook returns and so confirms the shell before anyone gets it.

Registration mirrors the login-proxy and command-frame registries: call
:func:`register_session_setup` from an ``init`` module, then name the hook
in lab data as ``"session_setup": "<name>"`` or as a table
``{"type": "<name>", ...params}``, exactly like ``power_control``.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from typing_extensions import final

from ..errors import describe_refused

# The error MOVED to `errors` -- `session.py` names it in an `except` arm at
# module level and must not import THIS module there (it is off the CLI startup
# import graph; see `SessionManager._apply_session_setup`). Re-exported so
# `from otto.host.session_setup import SessionSetupError` keeps working.
from ..registry import Ref, Registry, registration_boundary, resolved
from .command_frame import CommandFrame
from .errors import SessionSetupError as SessionSetupError  # noqa: PLC0414 — explicit re-export

if TYPE_CHECKING:
    from .session import HostSession, ShellSession

__all__ = [
    "SESSION_SETUPS",
    "SessionSetupEntry",
    "SetupContext",
    "register_session_setup",
    "session_setup_from_spec",
]

SetupKind = Literal["default", "named", "exec_pool", "bridge"]
"""Which session is being set up. A hook that provisions something once (a
database) does it on ``"default"`` and only *enters* on the others."""


@final
@dataclass(frozen=True, kw_only=True)
class SetupContext:
    """Everything a hook may need besides the session itself.

    Deliberately NOT the host object: ``host.run()`` re-enters the session
    lock that is held while the hook runs and would deadlock. Host-specific
    data rides in :attr:`params`.
    """

    host_id: str
    host_name: str
    user: str
    """Identity the session is in when the hook starts (``""`` when the family
    tracks none). The hook must not change it; becoming someone is a login
    proxy's job."""
    params: dict[str, Any]
    kind: SetupKind


SessionSetupFn = Callable[["HostSession", SetupContext], Awaitable[None]]
"""``async def setup(session, ctx) -> None``."""


@dataclass(frozen=True)
class SessionSetup:
    """The runtime value a host carries: which hook, with which params."""

    name: str
    params: dict[str, Any] = field(default_factory=dict)


@final
@dataclass(frozen=True)
class SessionSetupEntry:
    """The record :data:`SESSION_SETUPS` stores: the hook, or a ``Ref`` naming it."""

    fn: "SessionSetupFn | Ref"
    """The hook; a :class:`~otto.registry.Ref` is imported at its first use."""


def _check_session_setup_fn(name: str, fn: object) -> None:
    """Refuse a hook that is not callable.

    One check, two call sites: ``validate`` runs it on a hook registered
    eagerly, ``check_resolved`` on the object a ``Ref`` names, once imported.
    """
    if not callable(fn):
        raise TypeError(f"session setup {name!r}: {fn!r} is not callable")


def _validate_session_setup_entry(name: str, entry: SessionSetupEntry, _proposed: object) -> None:
    if not isinstance(entry.fn, Ref):
        _check_session_setup_fn(name, entry.fn)


SESSION_SETUPS: "Registry[SessionSetupEntry]" = Registry(
    "session setup",
    entry=SessionSetupEntry,
    register_hint="otto.register_session_setup()",
    validate=_validate_session_setup_entry,
    check_resolved=lambda name, entry: _check_session_setup_fn(name, resolved(entry.fn)),
)
"""The session-setup hooks lab data can name, keyed by hook name."""


@registration_boundary
def register_session_setup(
    name: str, fn: "SessionSetupFn | Ref", *, overwrite: bool = False
) -> None:
    """Register *fn* under *name*; lab data selects it by that name.

    *fn* may be a :class:`~otto.registry.Ref` (``"module:function"``), imported
    and checked the first time a host's session runs the hook.

    Raises
    ------
    TypeError
        If *fn* is not callable.
    """
    SESSION_SETUPS.register(name=name, entry=SessionSetupEntry(fn), overwrite=overwrite)


def session_setup_from_spec(value: Any) -> SessionSetup | None:
    """Coerce a lab-data value into a :class:`SessionSetup`.

    Accepts ``None`` / an existing instance (pass-through, unchecked — an
    already-built :class:`SessionSetup` is trusted as-is), a ``str`` (a
    hook name with no params), or a ``dict`` with a ``type`` key whose
    remaining keys become the params — the ``power_control`` idiom. A name
    arriving as a string or inside a table is checked against the registry
    here as well as at lab load, so a directly-constructed host fails at
    construction, not at first command.
    """
    if value is None or isinstance(value, SessionSetup):
        return value
    if isinstance(value, str):
        SESSION_SETUPS.get(value)
        return SessionSetup(name=value)
    if isinstance(value, dict):
        cfg = dict(value)
        name = cfg.pop("type", None)
        if not isinstance(name, str):
            raise ValueError(  # noqa: TRY004 — existing API contract; test suite expects ValueError
                f"session_setup table must carry a string 'type' naming a registered "
                f"session setup; got {describe_refused(value)}"
            )
        SESSION_SETUPS.get(name)
        return SessionSetup(name=name, params=cfg)
    raise ValueError(f"cannot build a SessionSetup from {describe_refused(value)}")


async def apply_session_setup(
    session: "ShellSession",
    handle: "HostSession",
    ctx: SetupContext,
    setup: SessionSetup,
    target_frame: CommandFrame,
) -> None:
    """Run *setup*'s hook over *handle*, then enter *target_frame* on *session*.

    The ONE place the two failure shapes are wrapped, shared by the
    SessionManager and the login bridge: the hook raising (any exception →
    ``SessionSetupError(... failed: ...)``), and frame entry failing (the
    ``ConnectionError`` from a handshake that never confirmed → ``... left
    no shell that answers frame ...``). Wrapping here, inside the step,
    matters: ``SessionManager._ensure_session`` retries a bare
    ``ConnectionError`` as a transport race, and a hook failure is not one.
    Two exceptions pass through unchanged:
    :class:`~otto.host.errors.RawLandingError` from the hook — it is the hook
    author's bug, named for what it is — and
    :class:`~otto.host.errors.ConsoleError` from frame entry — a named console
    refusal (``login refused for '<user>'``, after a hook's
    ``console_login()`` typed a bad password) that already says precisely
    what failed and must not be relabelled as a hook that "left no shell".
    A ``ConsoleError`` the hook itself raises is wrapped like any other hook
    failure, its message kept in the ``SessionSetupError``'s.
    """
    from ..lifecycle import marked_as
    from .errors import ConsoleError, RawLandingError
    from .host import _HOLDS
    from .session import _ESTABLISHING

    fn = resolved(SESSION_SETUPS.get(setup.name).fn)
    # The hook's host is claimed as opening for the hook's duration, so a
    # call back into it (or into any host opening above it) is refused by
    # name (BaseHost._refuse_establishing). The line's turn is lent to it: what
    # the hook runs is inside the turn its caller holds, and a task it leaves
    # behind waits for the turn like any other caller. What the hook runs is the
    # user's, also where the session opens for an undo of otto's.
    try:
        with _HOLDS.lent(), _ESTABLISHING.claimed(ctx.host_id), marked_as(None):
            await fn(handle, ctx)
    except (RawLandingError, SessionSetupError):
        raise
    except Exception as exc:
        raise SessionSetupError(
            f"{ctx.host_id}: session setup {setup.name!r} failed: {exc}"
        ) from exc
    try:
        await session.enter_frame(frame=target_frame)
    except (SessionSetupError, ConsoleError):
        # A ConsoleError here is a NAMED refusal (e.g. "login refused for
        # 'root'"), raised by TelnetSession._fail_init -> _refused_login ->
        # ConsoleClient.refused_after_login once the post-hook handshake
        # times out after console_login() typed a bad password. It already
        # names the console and the failure precisely; relabelling it below
        # as a generic "left no shell" would bury the actual diagnosis in
        # __cause__ and mislead the operator into debugging the hook instead
        # of the credential.
        raise
    except ConnectionError as exc:
        raise SessionSetupError(
            f"{ctx.host_id}: session setup {setup.name!r} left no shell that answers "
            f"frame {target_frame.type_name!r}"
        ) from exc
