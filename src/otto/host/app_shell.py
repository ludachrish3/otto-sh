"""AppShell: an application's own prompt (mysql, ``python3``) driven inside a shell session.

:class:`AppShell` wraps an application living inside an already-open shell
session, driving it with :meth:`AppShell.cmd` and locking out the session's
sentinel-framed ``run`` while attached. :meth:`AppShell.cmd` parses a line's
output through :func:`otto.host.parsing.parsed_result`, the one parse-and-fail
for every command result.

The parsing engine (:class:`Parsed`, :func:`apply_parse`, :func:`parse_one`,
``parse_all`` and ``ParseMismatch``) lives in ``otto.host.parsing``; this
module re-exports those names, the same objects, so their old import path
keeps working.
"""

import asyncio
import inspect
import re
import uuid
from collections.abc import Awaitable, Callable, Coroutine, Mapping, Sequence
from contextlib import AsyncExitStack
from types import MappingProxyType, TracebackType
from typing import TYPE_CHECKING, Any, ClassVar

from pydantic import SecretStr
from typing_extensions import Self

from otto.result import CommandNotRunError, ShellResult
from otto.utils import Status

from ..errors import OttoError
from ..logger.mode import LogMode
from .command_frame import _refuse_launch_parts
from .connections import teardown_step
from .host import DEFAULT_COMMAND_TIMEOUT, Expect, Host, _normalize_expects
from .output_codec import _otto_groups_in
from .parsing import (  # noqa: F401 — the parsing engine's old import path: the same objects
    Parsed,
    ParseMismatch,
    _parse_region,
    _parsed_reader,
    apply_parse,
    parse_all,
    parse_one,
    parsed_result,
)

# isort: split
from .host import in_turn

if TYPE_CHECKING:
    from .session import HostSession

__all__ = [
    "AppShell",
    "AppShellActiveError",
    "AppShellExitedError",
    "AppShellLaunchError",
    "AppShellStatusError",
    "AppShellTimeoutError",
    "Parsed",
    "apply_parse",
    "parse_one",
]


class AppShellActiveError(OttoError, RuntimeError):
    """A shell session already has an :class:`AppShell` attached.

    Raised by :meth:`~otto.host.session.ShellSession.run_cmd` while a shell is
    attached — the sentinel command frame must never be typed into the app, so
    ``run()`` is locked out — and on entering an :class:`AppShell` whose session
    already owns an active shell (AppShells do not nest).
    """


class AppShellLaunchError(OttoError, RuntimeError):
    """An :class:`AppShell`'s launch command ended before the application's prompt.

    Nothing timed out: the launch finished, typically because the application
    is not installed or refused to start, and the session is back at its shell
    prompt, usable again. ``launch`` is the launch line, ``retcode``
    the status it ended with, and ``output`` everything it printed; the
    message quotes only the last lines of that output.
    """

    def __init__(self, message: str, *, launch: str, retcode: int, output: str) -> None:
        super().__init__(message)
        self.launch = launch
        self.retcode = retcode
        self.output = output


class AppShellExitedError(OttoError, RuntimeError):
    """The application of an :class:`AppShell` has exited; the session is at its POSIX shell.

    Raised by :meth:`AppShell.cmd` on a session that can tell, at once rather
    than after its timeout: by the call that reads the application's end
    (status 0 included, so a line that quits the application raises it too),
    and by every later call, which types nothing. ``command`` is that call's
    line, ``retcode`` the status the application ended with, and ``output``
    what it printed before it ended (empty for a later call); the message
    quotes only the last lines of that output. The shell stays attached, so
    ``run`` is still refused until its block is left.
    """

    def __init__(self, message: str, *, command: str, retcode: int, output: str) -> None:
        super().__init__(message)
        self.command = command
        self.retcode = retcode
        self.output = output


class AppShellStatusError(OttoError, RuntimeError):
    """The application of an :class:`AppShell` ended with a non-zero status.

    Raised only by :meth:`AppShell.raise_for_status`, never by leaving the
    block. ``retcode`` is the status (:attr:`AppShell.exit_status`) and
    ``output`` the last text the application printed before it ended, as
    the read that saw its end made it (a :meth:`AppShell.cmd`, or the
    leave); the message quotes only the last lines of that output.
    """

    def __init__(self, message: str, *, retcode: int, output: str) -> None:
        super().__init__(message)
        self.retcode = retcode
        self.output = output


# How many of the last lines read an AppShell error message quotes.
_ERROR_TAIL_LINES = 5


def _last_lines(text: str) -> str:
    """Return the last ``_ERROR_TAIL_LINES`` lines of *text*, its final newline dropped."""
    return "\n".join(text.removesuffix("\n").split("\n")[-_ERROR_TAIL_LINES:])


def _holds_line_break(source: str) -> bool:
    r"""Whether the pattern *source* holds a line break outside a negated class (``[^...]``).

    A line break is a literal LF or CR, or the escape ``\n`` or ``\r``; an
    escaped backslash (``\\``) is consumed first, so ``\\n`` is a backslash
    and an ``n``. Nothing else is detected: ``\x0a``, ``\s`` and ``(?s).``
    pass.
    """
    in_class = negated = False
    at = 0
    while at < len(source):
        char = source[at]
        counts = not (in_class and negated)
        if char == "\\":
            if counts and source[at + 1 : at + 2] in ("n", "r"):
                return True
            at += 2
            continue
        if char in "\r\n" and counts:
            return True
        if in_class:
            in_class = char != "]"
        elif char == "[":
            in_class = True
            at += 1
            negated = source[at : at + 1] == "^"
            at += int(negated)
            # A ``]`` first in a class is one of its members, not its end.
            at += int(source[at : at + 1] == "]")
            continue
        at += 1
    return False


class AppShellTimeoutError(OttoError, TimeoutError):
    """The application REPL's prompt did not return within the timeout.

    It means the application is still running, or the session cannot tell
    otherwise. On a session whose command frame can tell a launch that ended,
    it is not raised for a launch that ended before its prompt
    (:class:`AppShellLaunchError` is), nor for an application that exited
    during or before a :meth:`AppShell.cmd` (:class:`AppShellExitedError` is).
    The message quotes the last lines read.

    A *state* failure (the REPL is left in an unknown state), distinct from a
    *data* mismatch: :meth:`AppShell.cmd` marks the shell broken and the
    ``async with`` block, on unwind, skips ``quit_cmd`` and goes straight
    to the command-frame recovery handshake.

    On a session the caller passed in (rather than a host) that recovery
    cannot always confirm the POSIX shell is back; discard the session after
    this error rather than reusing it.
    """


# Give-up ceiling for leaving an application in ``_exit`` — NOT an expected
# wait: how long the application has to end after its quit line, and, when it
# has not, how long the interrupt's confirm then has. A responsive application
# ends at once and pays nothing here. A little larger than
# ``session._RECOVERY_TIMEOUT`` (5s) so a REPL that is merely CPU-starved (not
# wedged) still returns the POSIX shell under realistic ``-n auto`` contention,
# without the fast-fail post-timeout path inheriting the looser budget. See the
# app-shell recovery e2e.
_EXIT_RECOVERY_TIMEOUT = 10.0


def _app_line(app: "AppShell") -> object:
    """Return the turn of the session *app* types on, or ``None`` while it has none yet."""
    try:
        session = app.session
    except RuntimeError:
        return None
    return getattr(session._session, "_turn", None)  # noqa: SLF001 — intra-package: the turn of the session the application runs in


_in_app_turn = in_turn(_app_line)
"""Run an :class:`AppShell` line inside its session's turn: refusals, line and reply alike.

Concurrent lines to one application so take turns, in the order they were
sent, and each reads its own reply; a line still waiting when the
application ended or left is refused as one sent then would be."""


async def _close_quietly(session: "HostSession", host_name: str) -> None:
    """Close an application's own session; a failing close is only logged."""
    with teardown_step(host_name, "app-shell session close"):
        await session.close()


def _opens_as_its_user(host: object) -> bool:
    """Whether *host* chooses a session's user when it opens it (a container's ``docker exec -u``).

    Read off the host's class
    (:attr:`~otto.host.capability_grid.HostCapabilities.session_identity`);
    an object that only imitates a host may declare no capabilities, and is
    then opened as any other host is.
    """
    from .capability_grid import SessionIdentity  # read only when a session is opened

    capabilities = getattr(type(host), "capabilities", None)
    return getattr(capabilities, "session_identity", None) is SessionIdentity.bound_at_open


class AppShell:
    r"""Base class for an application REPL living inside a shell session.

    A subclass declares how to start the app (:attr:`launch`), how to recognise
    its prompt (:attr:`prompt`), and how to quit (:attr:`quit_cmd`); it may add
    methods that build on :meth:`cmd`. Construct it on an open
    :class:`~otto.host.session.HostSession` (borrowed, left open) or on a
    host (a session of its own, closed at the end), enter it with
    ``async with``, then drive the REPL with :meth:`cmd`::

        class MySql(AppShell):
            launch = "mysql --pager=cat"
            prompt = re.compile(r"mysql> \Z")
            quit_cmd = "quit"


        async with MySql(session) as sql:
            rows = (await sql.cmd("SELECT id FROM users;", parse=list[Row])).parsed

    While attached, the session's sentinel-framed
    :meth:`~otto.host.session.HostSession.run` is locked out (raises
    :class:`AppShellActiveError`) so the command frame is never typed into the
    app; raw ``send`` / ``expect`` stay available. :class:`AppShell` is a plain
    class, not a pydantic model.
    """

    launch: ClassVar[str]
    """Command that starts the application REPL (sent with a trailing newline)."""

    prompt: ClassVar[re.Pattern[str]]
    r"""Pattern matching the app's prompt. A ``str`` is compiled at
    class-definition time; an end-anchored pattern (``r"...\Z"``) is recommended
    so a prompt-looking substring in the output cannot match early.

    The read returns at every line end, so the prompt is matched in the line
    being read, alone, and never sees an earlier one. A pattern that holds a
    line break (the character, or ``\n`` or ``\r``, outside a ``[^...]``
    class) is refused with :exc:`TypeError` where the class is defined:
    write the part after the last line break. One that needs the line break
    before the prompt in a way the check cannot see (through ``\s``, an
    escape such as ``\x0a``, or a negated class) is accepted but never
    matches, however the text arrives. A pattern that defines a group named
    ``sentinel``, ``newline`` or ``expect_<n>`` (names otto's own read
    uses) is refused with :exc:`TypeError` there too: rename the group."""

    args: ClassVar[Sequence[str]] = ()
    """Arguments placed after :attr:`launch`, each quoted by the session's
    command frame; a constructor's ``args=`` follow these."""

    env: ClassVar[Mapping[str, str]] = MappingProxyType({})
    """Environment variables set for the first command word of :attr:`launch`
    (``NAME=value`` words before it), each value quoted by the session's
    command frame; a constructor's ``env=`` is merged over these. Values are
    ``str``: a secret value is not supported yet."""

    quit_cmd: ClassVar[str] = "exit"
    """Line sent on a clean context exit to leave the REPL."""

    user: ClassVar[str | None] = None
    """Cred login to become before launching; ``None`` keeps the session's current user."""

    cmd_timeout: ClassVar[float] = DEFAULT_COMMAND_TIMEOUT
    """Class-level default seconds to wait for the prompt on launch and
    :meth:`cmd`. Overridable per-shell via the constructor's ``timeout=``
    (governs the launch wait and
    becomes the default for every :meth:`cmd` in that session), and per-command
    via ``cmd(timeout=)`` (wins over both)."""

    def __init__(
        self,
        target: "HostSession | Host",
        *,
        args: Sequence[str] | None = None,
        env: Mapping[str, str] | None = None,
        user: str | None = None,
        timeout: float | None = None,
    ) -> None:
        """Hold what one run of the application needs; nothing is typed and no lock is taken.

        *target* is a :class:`~otto.host.session.HostSession`, borrowed (it
        is left open), or a host (anything with ``open_session``), on which
        entering the ``async with`` opens a session of its own and leaving
        closes it. Anything else, an un-awaited ``host.open_session(...)``
        included, is refused with :exc:`TypeError`.

        *user*, else :attr:`user`, is the user the application runs as: a
        borrowed session is switched back when the block ends, a session of
        its own is not (it is closed). Nothing is switched when the session
        already runs as that user. On a container a session of its own opens
        as *user* (``docker exec -u``) and nothing is switched; a borrowed
        container session that runs as another user is refused, since its
        user is fixed when it opens: open it with
        ``host.open_session(name, user=...)``.

        *timeout*, if given, is this run's default prompt-wait: it governs the
        launch wait and every :meth:`cmd` that passes no ``timeout=`` of its
        own; :attr:`cmd_timeout` otherwise.

        *args* follow :attr:`args` and *env* is merged over :attr:`env`; the
        class attributes are left as they are. Both are placed on the launch
        line when the block is entered, quoted by the session's command
        frame. A secret value (``SecretStr``) in the environment is refused
        here with :exc:`TypeError`: it is not supported yet.
        """
        # Imported here, not at module scope: session.py imports this module lazily.
        from .session import HostSession

        name = type(self).__name__
        if isinstance(target, HostSession):
            self._session: HostSession | None = target
            self._host: Host | None = None
        elif callable(getattr(target, "open_session", None)):
            self._session = None
            self._host = target
        else:
            if isinstance(target, Coroutine):
                # Never awaited by anyone: closed, so the refusal is the only report.
                target.close()
            hint = (
                "; await host.open_session(...) first, or pass the host itself"
                if inspect.isawaitable(target)
                else ""
            )
            raise TypeError(
                f"{name} runs on a HostSession or on a host (an object with open_session), "
                f"not on {type(target).__name__}{hint}"
            )
        self._args: Sequence[str]
        if isinstance(args, str) or isinstance(self.args, str):
            # Kept whole, not split into characters: the launch build refuses it by name.
            self._args = args if isinstance(args, str) else self.args
        else:
            self._args = (*self.args, *(args or ()))
        for where, given in ((f"{name}.env", self.env), (f"{name}(env=...)", env or {})):
            if not isinstance(given, Mapping):
                # Merged below: refused here by name, before the merge fails as a bare TypeError.
                raise TypeError(
                    f"{where} is a {type(given).__name__}; env must be a mapping of "
                    f"names to values, such as {{'NAME': 'value'}}"
                )
        self._env: dict[str, str] = {**self.env, **(env or {})}
        for key, value in self._env.items():
            if isinstance(value, SecretStr):
                raise TypeError(
                    f"{name}: env {key!r} is a secret value; secret values are not "
                    f"supported yet in an application's environment"
                )
        self._user = user if user is not None else self.user
        # Set by the first entry, whether or not it succeeds: an object is
        # one run of the application.
        self._entered = False
        # What leaving the block undoes, in order; set once entry succeeded.
        self._exits: AsyncExitStack | None = None
        # This session's effective default prompt-wait: the per-session
        # override if one was given at construction, else the class default.
        self._timeout = timeout if timeout is not None else self.cmd_timeout
        # Set when a prompt wait times out: the REPL state is unknown, so exit
        # skips quit_cmd and goes straight to POSIX-shell recovery.
        self._broken = False
        # Whether the session's command frame can tell a launch that ended
        # from a slow one; decided once at launch, from the active frame.
        self._bracketed = False
        # The line ending each reply's output loses at its end, as a run's
        # does: what the launch's read found (LaunchStarted), set once.
        self._line_ending = "\n"
        # The status the application ended with, once a read saw its end:
        # every later cmd() is refused, and the exit types nothing.
        self._exited: int | None = None
        # What the application printed before it ended, as the read that saw
        # its end (a cmd() or the leave) made its output.
        self._exit_output = ""

    def __init_subclass__(cls, **kwargs: Any) -> None:
        """Reject a subclass missing ``launch``/``prompt``; compile a ``str`` prompt.

        Runs at class-definition time (the plain-class analogue of
        :meth:`Parsed.__pydantic_init_subclass__`) so a misdeclared shell fails
        on import, never at entry.
        """
        super().__init_subclass__(**kwargs)
        missing = [name for name in ("launch", "prompt") if not hasattr(cls, name)]
        if missing:
            raise TypeError(
                f"{cls.__name__} must define ClassVar(s) {missing} — an AppShell "
                f"subclass needs both a launch command and a prompt pattern"
            )
        if isinstance(cls.prompt, str):
            cls.prompt = re.compile(cls.prompt)
        if not isinstance(cls.prompt, re.Pattern):
            raise TypeError(
                f"{cls.__name__}.prompt must be a str or compiled re.Pattern, "
                f"got {type(cls.prompt).__name__}"
            )
        source = cls.prompt.pattern
        if _holds_line_break(source):
            raise TypeError(
                f"{cls.__name__}.prompt {source!r} holds a line break; a prompt is matched "
                f"in the line being read, so write the part after the last line break "
                f"(for example r'> \\Z')"
            )
        if taken := _otto_groups_in(cls.prompt):
            raise TypeError(
                f"{cls.__name__}.prompt {source!r} defines the group {taken[0]!r}, a name "
                f"otto's own read uses; rename the group"
            )

    @property
    def session(self) -> "HostSession":
        """The session the application runs in.

        The borrowed session; on a host, the session entering the block
        opened.

        Raises:
            RuntimeError: the target is a host and the block was not entered.
        """
        if self._session is None:
            name = type(self).__name__
            raise RuntimeError(
                f"{name} has no session yet: on a host its session is opened when "
                f"its async with is entered"
            )
        return self._session

    async def __aenter__(self) -> Self:
        """Open the session (on a host), take the lock, switch the user, launch the application.

        In that order, and the lock comes before anything is typed: a session
        that already runs an application is refused with
        :class:`AppShellActiveError` with nothing typed into it. A step that
        fails undoes the ones before it (the user switched back, the lock
        released, a session of its own closed) and its own error is the one
        raised. An object is entered once, whether or not that entry
        succeeded.
        """
        self._refuse_a_second_entry()
        async with AsyncExitStack() as exits:
            session = await self._open(exits)
            self._take_lock(session)
            exits.callback(self._release_lock, session)
            launch = self._launch_line(session)
            await self._become(session, exits)
            await self._start(session, launch)
            exits.push_async_exit(self._quiet_when_failing(self._leave, "app-shell exit"))
            self._exits = exits.pop_all()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> bool:
        """Leave the application, switch the user back, close a session of its own.

        Each step runs when one before it raised. When the block raised, a
        step that fails is logged and the block's own exception is the one
        that escapes; on a clean block a failing leave or switch back is
        raised, since the session may still be inside the application. A
        failing close of a session of its own is always only logged.
        """
        exits, self._exits = self._exits, None
        if exits is None:
            return False
        return bool(await exits.__aexit__(exc_type, exc, tb))

    def _refuse_a_second_entry(self) -> None:
        """Refuse a second ``async with`` on this object: it is one run of the application."""
        if self._entered:
            name = type(self).__name__
            raise RuntimeError(
                f"this {name} was already entered once; construct another {name} "
                f"to run the application again"
            )
        self._entered = True

    async def _open(self, exits: AsyncExitStack) -> "HostSession":
        """Return the borrowed session, or open one on the host and schedule its close.

        On a host that chooses a session's user when it opens it (a
        container: ``docker exec -u``), a session for this run's user is
        opened as that user, so :meth:`_become` has nothing to switch.
        Anywhere else, and with no user, the session opens as the host's own
        and :meth:`_become` switches it.
        """
        if self._host is None:
            return self.session
        from .session import _APP_SHELL_PREFIX, HostSession

        host = self._host
        host_name = str(getattr(host, "name", type(host).__name__))
        name = f"{_APP_SHELL_PREFIX}{type(self).__name__.lower()}_{uuid.uuid4().hex[:6]}__"
        if self._user is not None and _opens_as_its_user(host):
            opened = await host.open_session(name, user=self._user)
        else:
            opened = await host.open_session(name)
        if not isinstance(opened, HostSession):
            close = getattr(opened, "close", None)
            if inspect.iscoroutinefunction(close):
                with teardown_step(host_name, "app-shell session close"):
                    await close()
            raise TypeError(
                f"{type(self).__name__}: {type(host).__name__}.open_session({name!r}) "
                f"returned {type(opened).__name__}, not a HostSession"
            )
        exits.push_async_callback(_close_quietly, opened, host_name)
        self._session = opened
        return opened

    def _take_lock(self, session: "HostSession") -> None:
        """Refuse a session that already runs an application, else take its lock."""
        inner = session._session  # noqa: SLF001 — intra-package access to the HostSession's ShellSession to take the app-shell lock
        active = inner._app_shell  # noqa: SLF001 — intra-package read of the ShellSession app-shell lock
        if active is not None:
            raise AppShellActiveError(
                f"{type(active).__name__} is already attached to this session; "
                f"AppShells do not nest"
            )
        inner._app_shell = self  # noqa: SLF001 — intra-package write taking the ShellSession app-shell lock

    def _holds_lock(self, session: "HostSession") -> bool:
        """Whether this object holds *session*'s application lock."""
        return session._session._app_shell is self  # noqa: SLF001 — intra-package read of the ShellSession app-shell lock

    def _release_lock(self, session: "HostSession") -> None:
        """Release the session's lock if this object still holds it."""
        if self._holds_lock(session):
            session._session._app_shell = None  # noqa: SLF001 — release the app-shell lock

    def _launch_line(self, session: "HostSession") -> str:
        """Return the line that starts the application, refused here if *session* would not type it.

        Decides, once, whether the launch is typed inside the session's
        frame; the refusals run before the user switch, so a refused launch
        types nothing at all.

        The line is :attr:`launch` with this run's environment and arguments,
        built by the session's command frame (a dry run's is its host's):
        what is typed, logged, announced and named in an error.
        """
        frame = session._session._frame  # noqa: SLF001 — intra-package read of the session's command frame
        # Run here too, so a custom frame's own launch_line never sees what no frame can place.
        _refuse_launch_parts(args=self._args, env=self._env)
        launch = frame.launch_line(launch=self.launch, args=self._args, env=self._env)
        self._bracketed = session._brackets_launch  # noqa: SLF001 — intra-package read of the session's frame capability
        session._refuse_launch(launch, framed=self._bracketed, timeout=self._timeout)  # noqa: SLF001 — intra-package: the launch's own refusals, typing nothing
        return launch

    async def _become(self, session: "HostSession", exits: AsyncExitStack) -> None:
        """Switch *session* to this run's user, unless it already runs as them.

        A borrowed session is switched for the block (``as_user``) and the
        switch back is scheduled; a session of its own is switched for good
        (``switch_user``): it is closed next. A switch refused before
        anything was typed (no terminal, no credentials, a dry run, a
        container's session, whose user is chosen when it opens) is raised
        with this class named in front of its message.
        """
        user = self._user
        if user is None or session.current_user == user:
            return
        try:
            if self._host is not None:
                await session.switch_user(user=user)
                return
            scope = session.as_user(user=user)
            await scope.__aenter__()
        except (CommandNotRunError, NotImplementedError) as refused:
            refused.args = (f"{type(self).__name__}(user={user!r}): {refused}", *refused.args[1:])
            raise
        exits.push_async_exit(self._quiet_when_failing(scope.__aexit__, "app-shell user undo"))

    async def _leave(self, *_exc: object) -> None:
        """Leave the application (the exit step ``__aexit__`` runs first)."""
        await self._exit()

    def _quiet_when_failing(
        self, step: "Callable[..., Awaitable[bool | None]]", what: str
    ) -> "Callable[..., Awaitable[bool]]":
        """Wrap the exit *step*: raised on a clean exit, logged when something already raised."""
        name = type(self).__name__

        async def exit_step(
            exc_type: type[BaseException] | None,
            exc: BaseException | None,
            tb: TracebackType | None,
        ) -> bool:
            if exc is None:
                return bool(await step(exc_type, exc, tb))
            # Something already failing, commonly a dead transport: this step
            # raising would REPLACE that exception with teardown noise.
            with teardown_step(name, what):
                await step(exc_type, exc, tb)
            return False

        return exit_step

    async def _start(self, session: "HostSession", launch: str) -> None:
        """Launch the application and wait for its first prompt, releasing the lock on failure.

        A launch that ends before its prompt raises
        :class:`AppShellLaunchError`; one that neither ends nor prompts in
        time raises :class:`AppShellTimeoutError`, its session already
        stopped by the launch step; a dead transport or cancellation
        surfaces unchanged. Either way a shell that never started leaves the
        session unlocked (and its ``run`` usable again) before a user switch
        is undone.
        """
        # Imported here, not at module scope: session.py imports this module lazily.
        from .session import LaunchStarted

        inner = session._session  # noqa: SLF001 — intra-package access to the HostSession's ShellSession for the lock release
        try:
            result = await session._launch(  # noqa: SLF001 — intra-package launch step
                launch, started=self.prompt, framed=self._bracketed, timeout=self._timeout
            )
        except BaseException:
            # The launch failed before the shell attached (dead transport,
            # cancellation, a refused line): release the lock and let the real
            # error surface instead of a misleading AppShellActiveError on the
            # next run().
            self._release_lock(session)
            raise
        if isinstance(result, LaunchStarted):
            self._line_ending = result.line_ending
            inner._last_app = self  # noqa: SLF001 — intra-package write of the session's last application
            return
        self._release_lock(session)
        name = type(self).__name__
        if result.timed_out:
            read = result.output.removeprefix(result.msg).removeprefix("\n")
            message = (
                f"{name}: prompt {self.prompt.pattern!r} not seen "
                f"within {self._timeout}s of launch {launch!r}"
            )
            if not self._bracketed:
                message += (
                    "; this session's command frame cannot tell a failed launch from a slow one"
                )
            if not session.reads_a_terminal:
                message += (
                    "; this session does not read a terminal, and an application that "
                    "prompts only on a terminal needs a session opened with terminal=True"
                )
            if read:
                message += f"; last lines read:\n{_last_lines(read)}"
            raise AppShellTimeoutError(message)
        output = result.output
        message = f"{name}: launch {launch!r} ended with status {result.retcode} before its prompt"
        if output:
            message += f": {_last_lines(output)}"
        raise AppShellLaunchError(message, launch=launch, retcode=result.retcode, output=output)

    async def cmd(
        self,
        text: str,
        *,
        parse: Any = None,
        expects: Expect | list[Expect] | None = None,
        timeout: float | None = None,
        log: LogMode = LogMode.DEFAULT,
    ) -> ShellResult:
        """Run one line in the REPL and return its :class:`~otto.result.ShellResult`.

        Sends ``text`` and waits for the next :attr:`prompt`; the prompt is
        never part of the output, nor, on a session that reads a terminal, a
        first line equal to ``text`` (the terminal's echo). What remains is
        :attr:`~otto.result.ShellResult.output`, made from it as a ``run``'s
        is (:meth:`~otto.host.command_frame.CommandFrame.output_of`, the
        command output contract). The
        line is logged once as a command line, and each output line as it
        arrives; neither the echo nor the prompt is logged. With a
        ``parse`` spec the output is fed to :func:`apply_parse`, and what it
        made is :attr:`~otto.result.ShellResult.parsed`. A parse mismatch is a *data*
        problem — it returns a failed :class:`~otto.result.ShellResult` with the
        output preserved, not an exception. Two errors say the application is
        not answering, and each means one thing:

        - :class:`AppShellExitedError`: the application has exited (the line
          quit it, status 0 included, or it had already ended). Raised at once,
          on a session whose command frame can tell a launch that ended; when
          the application's end had already arrived, the line is not typed.
          The shell is not marked broken, every later call raises it too without
          typing its line, and leaving the block types no quit line.
        - :class:`AppShellTimeoutError`: the prompt did not come back in time
          while the application may still be running (or on a session that
          cannot tell that it exited). The shell is marked broken.

        Any other failure once the line is typed (a cancellation, a log
        callback that raises) also marks the shell broken and surfaces
        unchanged: leaving the block then interrupts the application and
        confirms the shell, and never types :attr:`quit_cmd`. After a timeout or
        a failure a later ``cmd`` in the block is typed as it is, with
        nothing interrupting the application first, and its output can begin
        with the rest of the earlier reply; after a cancellation the session's
        next use interrupts and confirms its shell first. A lost transport
        leaves the session dead, and nothing more is typed.

        ``expects`` are ``(pattern, response)`` pair(s) for a question the
        application asks before it prompts again, as for
        :meth:`~otto.host.host.BaseHost.run`: the response is written when
        the pattern matches, and the question stays in the output, inside
        its line. A response a local terminal would cut is refused before
        anything is typed.

        ``timeout``, if given, overrides this session's default prompt-wait for
        this call only; otherwise the default set by the constructor's
        ``timeout=`` is used (which itself falls back to :attr:`cmd_timeout`).

        ``log`` is whether to log the line and its output for this call, as
        for :meth:`~otto.host.host.BaseHost.run`.
        """
        answers = _normalize_expects(expects)
        name = type(self).__name__
        if self._exited is not None:
            raise AppShellExitedError(
                f"{name}: the application has exited (status {self._exited}); "
                f"{text!r} was not sent",
                command=text,
                retcode=self._exited,
                output="",
            )
        session = self._session
        if session is None or not self._holds_lock(session):
            # One refusal for both targets, before anything is typed: outside
            # its block the session's shell, or another application, has the line.
            raise RuntimeError(
                f"{name} is not inside its async with block; cmd() runs only while "
                f"the block holds the application"
            )
        wait = timeout if timeout is not None else self._timeout
        inner = session._session  # noqa: SLF001 — intra-package read of whether the line was typed
        try:
            reply = await session._app_cmd(  # noqa: SLF001 — intra-package: the line, read to the prompt or the launch's end
                text,
                prompt=self.prompt,
                bracketed=self._bracketed,
                expects=answers,
                timeout=wait,
                log=log,
                ended=self._record_exit,
            )
        except (TimeoutError, asyncio.TimeoutError) as exc:
            self._broken = True
            raise AppShellTimeoutError(
                f"{name}: prompt {self.prompt.pattern!r} not seen within {wait}s of {text!r}"
            ) from exc
        except BaseException:
            # Once the line's write started, a read that ended neither at the
            # prompt nor at the END record left the application in a state
            # nobody knows: the leave interrupts it. A line refused before it
            # was typed leaves the application at its prompt.
            if inner._line_started or not inner.alive:  # noqa: SLF001 — intra-package read of whether the line's write started
                self._broken = True
            raise
        # The engine left out the echo and the prompt: the rest becomes the
        # output through the frame, as a run's body does.
        output = session._app_output(reply.text, line_ending=self._line_ending)  # noqa: SLF001 — intra-package: the command output contract
        if (status := reply.status) is not None:
            self._exit_output = output
            if inner._line_started:  # noqa: SLF001 — intra-package read of whether the line was typed
                message = (
                    f"{name}: the application had exited with status {status} "
                    f"when {text!r} was sent or answered"
                )
            else:
                # Its end had already arrived: the look found it and typed nothing.
                message = (
                    f"{name}: the application had already exited with status {status}; "
                    f"{text!r} was not sent"
                )
            if output:
                message += f": {_last_lines(output)}"
            raise AppShellExitedError(message, command=text, retcode=status, output=output)
        return parsed_result(ShellResult(status=Status.Success, command=text, output=output), parse)

    # Wrapped here rather than decorated, which reads the same: the whole
    # line, its refusals included, runs inside its session's turn.
    cmd = _in_app_turn(cmd)  # ty: ignore[invalid-assignment] — the same signature, wrapped

    @property
    def exit_status(self) -> int | None:
        """The status the application ended with, or ``None`` while it is not known.

        ``None`` while the application runs, and after a launch that failed.
        Set by the read that saw the application's end: a :meth:`cmd`
        during which it exited (before :class:`AppShellExitedError` is
        raised), or the leave, which on a session whose command frame can
        tell a launch that ended reads the status the quit line ended it
        with. It stays ``None`` after a leave that had to interrupt the
        application, and on a frame that cannot report an application's
        end.
        """
        return self._exited

    def raise_for_status(self) -> Self:
        """Raise :class:`AppShellStatusError` for a known non-zero :attr:`exit_status`.

        Returns this application when the status is ``0`` or ``None`` (not
        known), so a call can be chained. Leaving the block never raises for
        the status: only this does.
        """
        status = self._exited
        if status is None or status == 0:
            return self
        name = type(self).__name__
        message = f"{name}: the application ended with status {status}"
        if self._exit_output:
            message += f": {_last_lines(self._exit_output)}"
        raise AppShellStatusError(message, retcode=status, output=self._exit_output)

    def _record_exit(self, status: int) -> None:
        """Record that the application ended with *status*, before its text is logged."""
        self._exited = status

    async def _exit(self) -> None:
        """Leave the REPL so that the POSIX shell is back, always releasing the lock.

        Types nothing for an application that has exited, interrupts a
        broken shell, or sends :attr:`quit_cmd` (``ShellSession._leave_app``).
        On a frame that reports the application's end the quit line is read
        to that end within ``_EXIT_RECOVERY_TIMEOUT``, and its status and text are
        recorded (:attr:`exit_status`); elsewhere the shell is confirmed. A
        shell that does not confirm leaves the session dead, and a leave
        that raises or is cancelled leaves it flagged for recovery. The lock
        is cleared in a ``finally`` so the session is always unlocked, even
        if quit or recovery raises.
        """
        # Imported here, not at module scope: session.py imports this module lazily.
        from .session import AppLeave

        session = self.session
        try:
            reply = await session._leave_app(  # noqa: SLF001 — intra-package: the handle leaves the app it launched
                AppLeave.NOTHING
                if self._exited is not None
                else AppLeave.INTERRUPT
                if self._broken
                else self.quit_cmd + "\n",
                deadline=_EXIT_RECOVERY_TIMEOUT,
                # As long as release 0.21.0 gave the application to hand the
                # shell back, whatever this run's own timeout.
                wait=_EXIT_RECOVERY_TIMEOUT if self._bracketed else None,
                ended=self._record_exit,
            )
            if reply is not None and reply.status is not None:
                self._exit_output = session._app_output(reply.text, line_ending=self._line_ending)  # noqa: SLF001 — intra-package: the command output contract
        finally:
            self._release_lock(session)
