"""AppShell parsing engine — ``Parsed`` models and the ``parse=`` dispatch.

This module holds both halves of otto's AppShell feature: the *parsing half* —
regex-backed pydantic models (:class:`Parsed`) and the functions that turn REPL
output into typed objects — and the interactive :class:`AppShell` REPL that
wraps an application (mysql, ``python3``) living inside an already-open shell
session, driving it with :meth:`AppShell.cmd` and locking out the session's
sentinel-framed ``run`` while attached.

A :class:`Parsed` subclass pairs a pydantic model with the compiled regex that
produces it. Named groups feed same-named fields; pydantic converts the
captured strings to the field types. A field typed as another ``Parsed``
subclass — or ``list[Sub]`` / ``Sub | None`` — is parsed *recursively* from the
region its group captured, so composite REPL output (mysql's bordered table
*and* its trailing stats line, say) maps to a nested object graph.

The public entry point is :func:`apply_parse`, which dispatches on the shape of
the ``parse=`` spec:

* a ``Parsed`` subclass  -> single :func:`parse_one` (``pattern.search``);
* ``list[Sub]``          -> :func:`parse_all` (``pattern.finditer``), where the
  empty list is a valid "zero rows" answer;
* any other callable     -> called as an escape hatch, its return value used
  verbatim and any exception surfaced as :class:`ParseMismatch`.
"""

import asyncio
import re
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any, ClassVar, get_args, get_origin

from pydantic import ValidationError
from typing_extensions import Self, override

from otto.models.base import OttoModel
from otto.result import ShellResult
from otto.utils import Status, annotation_is_subclass, unwrap_optional

from ..errors import OttoError
from .command_frame import _ANSI_RE
from .connections import teardown_step
from .host import DEFAULT_COMMAND_TIMEOUT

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


class ParseMismatch(OttoError, ValueError):  # noqa: N818 — spec-mandated public name; an `Error` suffix would break the documented AppShell API
    """Output did not match the model's pattern (or the callable raised)."""


class Parsed(OttoModel):
    """A pydantic model plus the regex that produces it.

    Named groups feed same-named fields; a field typed as another ``Parsed``
    subclass (or ``list[Sub]`` / ``Sub | None``) is recursively parsed from the
    region its group captured. Subclasses must define ``pattern`` as a compiled
    :class:`re.Pattern`; a class-definition-time check enforces that the
    pattern's named groups are a subset of the field names (typo guard) and a
    superset of the required fields (so pattern/model drift is impossible).
    Because every subclass self-checks at its own definition, nested models are
    validated automatically at each level.
    """

    pattern: ClassVar[re.Pattern[str]]

    @classmethod
    @override
    def __pydantic_init_subclass__(cls, **kwargs: Any) -> None:
        super().__pydantic_init_subclass__(**kwargs)
        pattern = getattr(cls, "pattern", None)
        if not isinstance(pattern, re.Pattern):
            raise TypeError(f"{cls.__name__} must define a compiled ClassVar 'pattern'")
        groups = set(pattern.groupindex)
        fields = set(cls.model_fields)
        required = {name for name, field in cls.model_fields.items() if field.is_required()}
        if groups - fields:
            raise TypeError(
                f"{cls.__name__}: pattern named groups {sorted(groups - fields)} "
                f"have no matching field"
            )
        if required - groups:
            raise TypeError(
                f"{cls.__name__}: required fields {sorted(required - groups)} "
                f"have no pattern named group"
            )
        # A ``list[X]`` field means "finditer the sub-model's pattern over the
        # region", so ``X`` must itself be a ``Parsed`` subclass; a scalar
        # element (``list[int]``) has no sub-pattern and is meaningless in the
        # region engine. Reject it LOUDLY here — otherwise it would fall through
        # ``_parse_region`` to a raw region string and, post the ValidationError
        # -> ParseMismatch wrap, silently downgrade an authoring error into a
        # quiet failed result.
        for field, info in cls.model_fields.items():
            inner = unwrap_optional(info.annotation)
            if get_origin(inner) is not list or _parsed_reader(inner) is not None:
                continue
            (element,) = get_args(inner)
            raise TypeError(
                f"{cls.__name__}.{field}: list fields must contain a Parsed subclass, got {element}"
            )


def _parsed_reader(spec: Any) -> "Callable[[str], Any] | None":
    """Return what reads text into *spec* when it is ``Sub`` or ``list[Sub]`` of a Parsed ``Sub``.

    The one decision between the two shapes, for a ``parse=`` spec
    (:func:`apply_parse`) and a field annotation (:func:`_parse_region`)
    alike; ``None`` for anything else, a generic alias such as
    ``dict[str, int]`` included (:func:`~otto.utils.annotation_is_subclass`).
    """
    if get_origin(spec) is list:
        (element,) = get_args(spec)
        if annotation_is_subclass(element, Parsed):
            return lambda text: parse_all(element, text)
        return None
    if annotation_is_subclass(spec, Parsed):
        return lambda text: parse_one(spec, text=text)
    return None


def _parse_region(annotation: Any, region: str | None) -> Any:
    """Interpret one group's captured ``region`` per its field ``annotation``.

    A ``None`` region (an optional group that did not participate) is passed
    through as ``None``. A ``Parsed``-typed field recurses via
    :func:`parse_one`; a ``list[Sub]`` field via :func:`parse_all`; any scalar
    field keeps the raw string for pydantic to convert.
    """
    if region is None:
        return None
    reader = _parsed_reader(unwrap_optional(annotation))
    return region if reader is None else reader(region)


def _from_match(model: type[Parsed], match: re.Match[str]) -> Parsed:
    """Build ``model`` from a match, recursing into nested ``Parsed`` fields.

    Only named groups (guaranteed a subset of the field names by the
    class-definition check) contribute to the data dict; fields without a
    matching group keep their defaults.
    """
    data = {
        name: _parse_region(model.model_fields[name].annotation, region)
        for name, region in match.groupdict().items()
    }
    try:
        return model(**data)
    except ValidationError as exc:
        # The regex matched but a captured string failed type conversion — a
        # DATA problem per spec §10, not a state problem. Surface it as the
        # uniform in-band failure signal so ``cmd`` returns a failed
        # ShellResult instead of leaking a raw pydantic ValidationError. This
        # routes parse_one, parse_all, and nested sub-model construction alike.
        raise ParseMismatch(f"{model.__name__}: matched but validation failed: {exc}") from exc


def parse_one(model: type[Parsed], *, text: str) -> Parsed:
    """Search ``text`` with ``model.pattern`` and build a single instance.

    Raises :class:`ParseMismatch` (naming the pattern) if nothing matches.
    """
    match = model.pattern.search(text)
    if match is None:
        raise ParseMismatch(f"{model.__name__}: no match for pattern {model.pattern.pattern!r}")
    return _from_match(model, match)


def parse_all(model: type[Parsed], text: str) -> list[Parsed]:
    """Return one ``model`` per ``finditer`` match; the empty list is valid."""
    return [_from_match(model, match) for match in model.pattern.finditer(text)]


def apply_parse(spec: Any, *, text: str) -> Any:
    """Apply a ``parse=`` spec to ``text`` and return the parsed value.

    ``spec`` is a :class:`Parsed` subclass (single :func:`parse_one`), a
    ``list[Sub]`` of one (:func:`parse_all`), or any other callable used as an
    escape hatch — its exceptions are wrapped in :class:`ParseMismatch`.
    """
    reader = _parsed_reader(spec)
    if reader is not None:
        return reader(text)
    if get_origin(spec) is list:
        (element,) = get_args(spec)
        raise TypeError(f"list parse spec element must be a Parsed subclass, got {element!r}")
    if callable(spec):
        try:
            return spec(text)
        except Exception as exc:
            # Name the exception type so a bare ``KeyError('x')`` reports
            # "KeyError: 'x'" rather than the opaque "'x'" (M12-2).
            raise ParseMismatch(f"{type(exc).__name__}: {exc}") from exc
    raise TypeError(f"unsupported parse spec: {spec!r}")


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
            rows = (await sql.cmd("SELECT id FROM users;", parse=list[Row])).value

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
    so a prompt-looking substring in the output cannot match early."""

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
            read = result.value.removeprefix(result.msg).removeprefix("\n")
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
        output = result.value or ""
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
        timeout: float | None = None,
    ) -> ShellResult:
        """Run one line in the REPL and return its :class:`~otto.result.ShellResult`.

        Sends ``text``, waits for the next :attr:`prompt`, and strips the echoed
        command line (if the app echoed it), ANSI sequences, and the matched
        prompt — what remains is :attr:`~otto.result.ShellResult.output`. With no
        ``parse`` the output is also the ``value``; with a ``parse`` spec the
        output is fed to :func:`apply_parse`. A parse mismatch is a *data*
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

        ``timeout``, if given, overrides this session's default prompt-wait for
        this call only; otherwise the session default set at :meth:`attach`
        time is used (which itself falls back to :attr:`cmd_timeout`).
        """
        name = type(self).__name__
        if self._exited is not None:
            raise AppShellExitedError(
                f"{name}: the application has exited (status {self._exited}); "
                f"{text!r} was not sent",
                command=text,
                retcode=self._exited,
                output="",
            )
        await self._session.send(text + "\n")
        wait = timeout if timeout is not None else self._timeout
        try:
            if self._bracketed:
                out, status = await self._session._expect_outcome(  # noqa: SLF001 — intra-package: the prompt or the launch's end
                    self.prompt, timeout=wait, ended=self._record_exit
                )
            else:
                out, status = await self._session.expect(self.prompt, timeout=wait), None
        except (TimeoutError, asyncio.TimeoutError) as exc:
            self._broken = True
            raise AppShellTimeoutError(
                f"{name}: prompt {self.prompt.pattern!r} not seen within {wait}s of {text!r}"
            ) from exc
        if status is not None:
            output = self._reduced(text, self._session._unmapped(out))  # noqa: SLF001 — intra-package: undo the terminal mapping once
            message = (
                f"{name}: the application had exited with status {status} "
                f"when {text!r} was sent or answered"
            )
            if output:
                message += f": {_last_lines(output)}"
            raise AppShellExitedError(message, command=text, retcode=status, output=output)
        # The echo and the prompt are cut on the text as read, which the
        # prompt's pattern is written against (a `\r\n` before it); the
        # terminal's mapping (a newline read back as CR LF) is then undone
        # once on what is left, as for an application that exited above.
        body = self._session._unmapped(self._strip_output(text, out))  # noqa: SLF001 — intra-package: undo the terminal mapping once
        if parse is None:
            return ShellResult(status=Status.Success, value=body, command=text, output=body)
        try:
            value = apply_parse(parse, text=body)
        except ParseMismatch as exc:
            return ShellResult(
                status=Status.Failed, value=None, msg=str(exc), command=text, output=body
            )
        return ShellResult(status=Status.Success, value=value, command=text, output=body)

    def _record_exit(self, status: int) -> None:
        """Record that the application ended with *status*, before its text is logged."""
        self._exited = status

    def _strip_output(self, text: str, out: str) -> str:
        """Reduce a raw ``expect`` capture, which ends at the prompt, to the command's output."""
        return self._reduced(text, out, prompt=self.prompt)

    @staticmethod
    def _reduced(text: str, body: str, *, prompt: re.Pattern[str] | None = None) -> str:
        """Reduce *body*, read for the line *text*, to the command's output.

        Removes ANSI control sequences, then, when a *prompt* is given, cuts
        at its last match, then drops a leading echoed copy of ``text`` (apps
        differ on whether they echo the input line). A multi-line ``text`` is
        only echo-matched on its first line, which is acceptable for the
        single-line commands AppShell targets.
        """
        body = _ANSI_RE.sub("", body)
        if prompt is not None:
            # The read returns data up to and including the prompt match, so
            # the prompt is at the tail: take the last match's start as the cut.
            last: re.Match[str] | None = None
            for match in prompt.finditer(body):
                last = match
            if last is not None:
                body = body[: last.start()]
        first, sep, rest = body.partition("\n")
        if sep and first.rstrip("\r") == text:
            body = rest
        return body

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
