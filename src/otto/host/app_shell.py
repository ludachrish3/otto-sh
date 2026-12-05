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
import re
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any, ClassVar

from typing_extensions import Self

from otto.result import ShellResult
from otto.utils import Status

from ..errors import OttoError
from ..logger.mode import LogMode
from .command_frame import _ANSI_RE
from .connections import teardown_step
from .host import DEFAULT_COMMAND_TIMEOUT, Expect, _normalize_expects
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

if TYPE_CHECKING:
    from .session import HostSession

__all__ = [
    "AppShell",
    "AppShellActiveError",
    "AppShellExitedError",
    "AppShellLaunchError",
    "AppShellTimeoutError",
    "Parsed",
    "apply_parse",
    "parse_one",
]


class AppShellActiveError(OttoError, RuntimeError):
    """A shell session already has an :class:`AppShell` attached.

    Raised by :meth:`~otto.host.session.ShellSession.run_cmd` while a shell is
    attached — the sentinel command frame must never be typed into the app, so
    ``run()`` is locked out — and by :meth:`AppShell.attach` when the session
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
    attaching context manager, on unwind, skips ``quit_cmd`` and goes straight
    to the command-frame recovery handshake.

    On the caller-owned :meth:`AppShell.attach` path that recovery cannot
    always confirm the POSIX shell is back; discard the session after this
    error rather than reusing it (see :meth:`AppShell.attach`).
    """


# Give-up ceiling for the app-shell teardown confirm in ``_exit`` — NOT an
# expected wait. Once the graceful path stopped SIGINT-racing the app's own exit
# (the wedge bug), a responsive shell confirms on the first probe and pays
# nothing here; this is only the point at which a genuinely-stuck shell is
# declared dead. A little larger than ``session._RECOVERY_TIMEOUT`` (5s) so a
# REPL that is merely CPU-starved (not wedged) still returns the POSIX shell
# under realistic ``-n auto`` contention, without the fast-fail post-timeout
# path inheriting the looser budget. See the app-shell recovery e2e.
_EXIT_RECOVERY_TIMEOUT = 10.0


class AppShell:
    r"""Base class for an application REPL living inside a shell session.

    A subclass declares how to start the app (:attr:`launch`), how to recognise
    its prompt (:attr:`prompt`), and how to quit (:attr:`quit_cmd`); it may add
    methods that build on :meth:`cmd`. Attach it to an already-open
    :class:`~otto.host.session.HostSession` with the :meth:`attach` async
    context manager, then drive the REPL with :meth:`cmd`::

        class MySql(AppShell):
            launch = "mysql --pager=cat"
            prompt = re.compile(r"mysql> \Z")
            quit_cmd = "quit"


        async with MySql.attach(session) as sql:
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

    quit_cmd: ClassVar[str] = "exit"
    """Line sent on a clean context exit to leave the REPL."""

    user: ClassVar[str | None] = None
    """Cred login to become before launching (Part-1 proxy machinery); ``None``
    keeps the session's current user."""

    cmd_timeout: ClassVar[float] = DEFAULT_COMMAND_TIMEOUT
    """Class-level default seconds to wait for the prompt on launch and
    :meth:`cmd`. Overridable per-session via ``timeout=`` on :meth:`attach` /
    :meth:`~otto.host.host.BaseHost.app_shell` (governs the launch wait and
    becomes the default for every :meth:`cmd` in that session), and per-command
    via ``cmd(timeout=)`` (wins over both)."""

    def __init__(self, *, session: "HostSession", timeout: float | None = None) -> None:
        self._session = session
        # This session's effective default prompt-wait: the per-session
        # override if one was given at attach() time, else the class default.
        self._timeout = timeout if timeout is not None else self.cmd_timeout
        # Set when a prompt wait times out: the REPL state is unknown, so exit
        # skips quit_cmd and goes straight to POSIX-shell recovery.
        self._broken = False
        # Whether the session's command frame can tell a launch that ended
        # from a slow one; decided once at launch, from the active frame.
        self._bracketed = False
        # The status the application ended with, once a read saw its end:
        # every later cmd() is refused, and the exit types nothing.
        self._exited: int | None = None

    def __init_subclass__(cls, **kwargs: Any) -> None:
        """Reject a subclass missing ``launch``/``prompt``; compile a ``str`` prompt.

        Runs at class-definition time (the plain-class analogue of
        :meth:`Parsed.__pydantic_init_subclass__`) so a misdeclared shell fails
        on import, never at attach time.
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

    @classmethod
    @asynccontextmanager
    async def attach(
        cls, session: "HostSession", *, timeout: float | None = None
    ) -> "AsyncGenerator[Self, None]":
        r"""Attach the shell to an already-open session (async context manager).

        Takes the session's app-shell lock, sends :attr:`launch`, waits for
        :attr:`prompt`, and yields the shell instance. While the block runs, the
        session's sentinel-framed ``run`` is locked out. On exit it sends
        :attr:`quit_cmd` (unless the shell is broken), confirms the POSIX shell
        via the command-frame recovery handshake, and releases the lock; the
        session itself is left open. Raises :class:`AppShellActiveError` if the
        session already has a shell attached, :class:`AppShellLaunchError` if
        the launch command ends before the prompt, or
        :class:`AppShellTimeoutError` if the launch prompt never arrives.

        ``timeout``, if given, becomes this session's default prompt-wait: it
        governs the launch wait below and is used by :meth:`cmd` for every call
        in the session that doesn't pass its own ``timeout=``. Falls back to
        :attr:`cmd_timeout` when omitted.

        .. note::
           A launch that times out is stopped before :class:`AppShellTimeoutError`
           is raised: the session interrupts the application and confirms its
           POSIX shell, as a timed-out ``run`` does. When the application
           survives the interrupt the session is marked dead and the error
           arrives up to about six seconds later, and the interrupt and the
           recovery probes are typed into that application. After a timeout
           inside the block, a REPL that ignores Ctrl+C and echoes the
           recovery marker back can spoof a successful recovery, so on this
           caller-owned ``attach`` path discard the session rather than reuse
           it. :meth:`~otto.host.host.BaseHost.app_shell` is unaffected: it
           owns and closes the session for you.
        """
        shell = cls(session=session, timeout=timeout)
        await shell._enter()
        try:
            yield shell
        except BaseException:
            # The body is already failing — commonly a dead transport — and
            # _exit's quit/recovery against that same transport raising here
            # would REPLACE the body's exception with exit noise (the G15
            # masking shape, spelled `_exit` so the finally-await rules
            # cannot see it). Best-effort: the body's error is the story.
            # On the clean path below a failed exit stays LOUD on purpose —
            # it means the session may still be parked inside the REPL,
            # which a caller-owned attach needs to hear (see the note
            # above); app_shell() discards the session either way.
            with teardown_step(cls.__name__, "app-shell exit"):
                await shell._exit()
            raise
        else:
            await shell._exit()

    async def _enter(self) -> None:
        """Take the lock, launch the app, and wait for its first prompt.

        The lock is released here on *any* launch failure — because ``_enter``
        raising means the :meth:`attach` context manager never runs its exit
        path, so nothing else would release it. A launch that ends before its
        prompt raises :class:`AppShellLaunchError`; one that neither ends nor
        prompts in time raises :class:`AppShellTimeoutError`, its session
        already stopped by the launch step; a dead transport or cancellation
        surfaces unchanged. Either way a shell that never started leaves the
        session unlocked (and its ``run`` usable again).
        """
        inner = self._session._session  # noqa: SLF001 — intra-package access to the HostSession's ShellSession to take the app-shell lock
        active = inner._app_shell  # noqa: SLF001 — intra-package read of the ShellSession app-shell lock
        if active is not None:
            raise AppShellActiveError(
                f"{type(active).__name__} is already attached to this session; "
                f"AppShells do not nest"
            )
        inner._app_shell = self  # noqa: SLF001 — intra-package write taking the ShellSession app-shell lock
        self._bracketed = self._session._brackets_launch  # noqa: SLF001 — intra-package read of the session's frame capability
        try:
            result = await self._session._launch(  # noqa: SLF001 — intra-package launch step
                self.launch, started=self.prompt, framed=self._bracketed, timeout=self._timeout
            )
        except BaseException:
            # The launch failed before the shell attached (dead transport,
            # cancellation, a refused line): release the lock and let the real
            # error surface instead of a misleading AppShellActiveError on the
            # next run().
            inner._app_shell = None  # noqa: SLF001 — release the lock: launch failed before the shell attached
            raise
        if result is None:
            return
        inner._app_shell = None  # noqa: SLF001 — release the lock: the app never reached its prompt
        name = type(self).__name__
        if result.timed_out:
            read = result.output.removeprefix(result.msg).removeprefix("\n")
            message = (
                f"{name}: prompt {self.prompt.pattern!r} not seen "
                f"within {self._timeout}s of launch {self.launch!r}"
            )
            if not self._bracketed:
                message += (
                    "; this session's command frame cannot tell a failed launch from a slow one"
                )
            if not self._session.reads_a_terminal:
                message += (
                    "; this session does not read a terminal, and an application that "
                    "prompts only on a terminal needs a session opened with terminal=True"
                )
            if read:
                message += f"; last lines read:\n{_last_lines(read)}"
            raise AppShellTimeoutError(message)
        output = result.output
        message = (
            f"{name}: launch {self.launch!r} ended with status {result.retcode} before its prompt"
        )
        if output:
            message += f": {_last_lines(output)}"
        raise AppShellLaunchError(
            message, launch=self.launch, retcode=result.retcode, output=output
        )

    async def cmd(
        self,
        text: str,
        *,
        parse: Any = None,
        expects: Expect | list[Expect] | None = None,
        timeout: float | None = None,
        log: LogMode = LogMode.NORMAL,
    ) -> ShellResult:
        """Run one line in the REPL and return its :class:`~otto.result.ShellResult`.

        Sends ``text``, waits for the next :attr:`prompt`, and removes ANSI
        sequences; the prompt is never part of the output, nor, on a session
        that reads a terminal, a first line equal to ``text`` (the terminal's
        echo). What remains is :attr:`~otto.result.ShellResult.output`. The
        line is logged once as a command line, and each output line as it
        arrives; neither the echo nor the prompt is logged. With a
        ``parse`` spec the output is fed to :func:`apply_parse`, and what it
        made is :attr:`~otto.result.ShellResult.parsed`. A parse mismatch is a *data*
        problem — it returns a failed :class:`~otto.result.ShellResult` with the
        output preserved, not an exception. Two errors say the application is
        not answering, and each means one thing:

        - :class:`AppShellExitedError`: the application has exited (the line
          quit it, status 0 included, or it had already ended). Raised at once,
          on a session whose command frame can tell a launch that ended; the
          shell is not marked broken, every later call raises it too without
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
        this call only; otherwise the session default set at :meth:`attach`
        time is used (which itself falls back to :attr:`cmd_timeout`).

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
        wait = timeout if timeout is not None else self._timeout
        inner = self._session._session  # noqa: SLF001 — intra-package read of whether the line was typed
        try:
            reply = await self._session._app_cmd(  # noqa: SLF001 — intra-package: the line, read to the prompt or the launch's end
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
        # The engine left out the echo and the prompt: only the ANSI
        # sequences are removed and the terminal's mapping undone, once.
        output = self._session._unmapped(_ANSI_RE.sub("", reply.text))  # noqa: SLF001 — intra-package: undo the terminal mapping once
        if (status := reply.status) is not None:
            message = (
                f"{name}: the application had exited with status {status} "
                f"when {text!r} was sent or answered"
            )
            if output:
                message += f": {_last_lines(output)}"
            raise AppShellExitedError(message, command=text, retcode=status, output=output)
        return parsed_result(ShellResult(status=Status.Success, command=text, output=output), parse)

    def _record_exit(self, status: int) -> None:
        """Record that the application ended with *status*, before its text is logged."""
        self._exited = status

    async def _exit(self) -> None:
        """Leave the REPL and confirm the POSIX shell, always releasing the lock.

        Sends :attr:`quit_cmd`, interrupts a broken shell, or types nothing
        for an application that has exited, and confirms the
        underlying POSIX shell is responsive again
        (``ShellSession._leave_app``); one that does not confirm leaves the
        session dead, and one that raises or is cancelled leaves it flagged
        for recovery. The lock is cleared in a ``finally`` so the
        session is always unlocked, even if quit or recovery raises.
        """
        # Imported here, not at module scope: session.py imports this module lazily.
        from .session import AppLeave

        inner = self._session._session  # noqa: SLF001 — intra-package access to the HostSession's ShellSession for the lock release
        try:
            await self._session._leave_app(  # noqa: SLF001 — intra-package: the handle leaves the app it launched
                AppLeave.NOTHING
                if self._exited is not None
                else AppLeave.INTERRUPT
                if self._broken
                else self.quit_cmd + "\n",
                deadline=_EXIT_RECOVERY_TIMEOUT,
            )
        finally:
            inner._app_shell = None  # noqa: SLF001 — always release the app-shell lock
