"""A two-dialect shell for session-setup tests.

Answers the BASH handshake and frame until a scripted *transition* line is
written, then answers only the ZEPHYR token and frame — a landing shell and
a target application on one console. With ``menu=True`` the landing state
echoes NOTHING (a boot menu that reads a digit) until the transition line.
With ``app_launch=`` set, a third state models an application an
:class:`~otto.host.app_shell.AppShell` attaches to: the exact launch line is
answered with the app's prompt, the exact quit line hands the console back to
bash, and everything else is met with silence.

The patterns are written against what the frames actually render
(:meth:`~otto.host.command_frame.BashFrame.frame` and friends), and each
dialect answers ONLY its own probes. That second half is the load-bearing
one: a shell that answered the other dialect's readiness probe would confirm
frame entry into a console it is not in, which is the exact failure
``SessionManager``'s post-hook confirmation exists to catch. So the READY
answers are anchored — bash's marker is answered only when it arrives as
the anchored probe line ``BashFrame.handshake`` renders (read through
:func:`~tests._fixtures.fake_shell.probe_marker`) and Zephyr's only
when the bare token is the whole line — because that is what the real shells
do: a bash marker typed at a Zephyr prompt comes back as
``stty: command not found`` with no marker in it, and a Zephyr marker typed
at a bash prompt comes back as ``bash: <marker>: command not found``, whose
marker is not at the start of a line and so cannot match the readiness
pattern.

The login-proxy identity probe is answered too, and its identity comes from
replaying the write log through the shared
:class:`~tests._fixtures.fake_shell.ShellModel` rather than from a pinned
string: who the shell is after ``su - <login>`` is a function of the lines
already sent, and a pinned answer is what let the identity half of the
resync go unexercised elsewhere.

The landing shell is INTERACTIVE, because the shells otto actually lands on
are: it starts with terminal echo on and a ``PS1``, the bash readiness
payload's own ``stty -echo`` turns the echo off, and from then on the prompt
is printed immediately before the next command's output ON THE SAME LINE —
which is what a real shell does and what defeated the line-anchored readiness
matcher on the live bed (the marker arrived as ``<prompt><marker>``, never at
a line start, so a second handshake on one session could not confirm). The
echoed command line and the prompt are the only console state modelled: this
shell EXECUTES nothing, so a later ``stty echo`` typed as a command does not
turn echo back on here. That is deliberate — every handshake after the first
is answered in the hostile echo-off state, which is the state the dialect's
payload has to survive. A real login bridge does restore echo before its
second handshake, so the bridge is friendlier in production than it is here.
"""

import asyncio
import re
from collections import deque
from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import Any
from unittest import mock

from pydantic import SecretStr

from otto.host import session as session_module
from otto.host.command_frame import _PROBE_VAR, READY_SUFFIX, RECOVER_SUFFIX
from otto.host.output_codec import PatternReader, ReadMatch
from otto.host.secret_wire import reveal
from otto.host.session import ShellSession, _PatternReaderTransport
from otto.host.terminal_mapping import CALIBRATION_COMMAND, SAVED_SETTINGS_PROBE
from tests._fixtures.fake_shell import (
    BashFramed,
    end_record_for,
    parse_bash_frame,
    probe_marker,
    replay,
    unquoted_body,
)

_ZEPHYR_FRAME_RE = re.compile(
    r"(__OTTO_[0-9a-f]+_BEGIN__)\r(.*)\rretval\r(__OTTO_[0-9a-f]+_END__)\r"
)
_ZEPHYR_RECOVER_RE = re.compile(r"(__OTTO_[0-9a-f]+_RECOVER__)\n")
_ZEPHYR_READY_RE = re.compile(r"\A(__OTTO_[0-9a-f]+_READY__)\n\Z")

FOUND_SETTINGS = (
    "500:5:bf:8a3b:3:1c:7f:15:4:0:1:0:11:13:1a:0:12:f:17:16:0:0:0:0:0:0:0:0:0:0:0:0:0:0:0:0"
)
"""The ``stty -g`` record :class:`DialectShell` prints while echo is on: the settings found."""

CHANGED_SETTINGS = (
    "500:5:bf:8a33:3:1c:7f:15:4:0:1:0:11:13:1a:0:12:f:17:16:0:0:0:0:0:0:0:0:0:0:0:0:0:0:0:0"
)
"""The record it prints once a handshake turned echo off: what a save after the first would read."""


class DialectShell:
    def __init__(  # noqa: PLR0913 — one keyword per scripted behaviour of the fake
        self,
        *,
        transition: str = "python3\n",
        menu: bool = False,
        user: str = "admin",
        has_stty_g: bool = True,
        app_launch: str | None = None,
        app_prompt: str = "app> ",
        app_quit: str = "quit\n",
        app_banner: str = "",
        app_replies: dict[str, str] | None = None,
        app_greets: bool = True,
        app_dies_on_interrupt: bool = False,
        replies: dict[str, tuple[str, int]] | None = None,
        end_with_probe: bool = False,
        app_exits_on: dict[str, int] | None = None,
        stray_blocks: frozenset[str] = frozenset(),
    ) -> None:
        self.transition = transition
        self.menu = menu
        self.user = user
        # Whether `stty -g` prints a record: False models a target without
        # `stty` (#953), whose save prints nothing.
        self.has_stty_g = has_stty_g
        # *app_launch* and *app_quit* are whole LINES, terminator included,
        # exactly as ``AppShell`` writes them (``launch + "\n"``).
        self.app_launch = app_launch
        self.app_prompt = app_prompt
        self.app_quit = app_quit
        # What the app prints before its prompt, the lines it answers (each
        # reply is followed by the prompt), whether it prints anything for its
        # launch, and whether a Ctrl+C ends it.
        self.app_banner = app_banner
        self.app_replies = app_replies or {}
        self.app_greets = app_greets
        self.app_dies_on_interrupt = app_dies_on_interrupt
        # Scripted bash commands: the output and status in place of the
        # default ``bash:<cmd>`` and ``0``.
        self.replies = replies or {}
        # Whether the END record a launch frame owes is printed with the quit
        # line (False) or held and printed ahead of the next probe's reply.
        self.end_with_probe = end_with_probe
        # The app lines that end the app with a status: the line's reply (if
        # any), then the owed END record, and the shell is back. Once an app
        # has so exited (or ended on its own, ``app_exits``), an unframed line
        # typed at the shell is answered as a command bash cannot find, or,
        # for a line in *stray_blocks*, starts something that never answers
        # again (probes included).
        self.app_exits_on = app_exits_on or {}
        self.stray_blocks = stray_blocks
        self._app_exited = False
        self._blocked = False
        # The launch frame the app was started from, whose END record is owed
        # when the app ends; None for a bare launch line or no app running.
        self.pending: BashFramed | None = None
        self._launch_reply: str | None = None
        self._held_end = ""
        self._prefix = ""
        self.mode = "bash"
        self.writes: list[str] = []
        self.commands: list[tuple[str, str]] = []  # (mode, command)
        # Terminal state, as a real interactive shell keeps it: echo starts on
        # and the bash handshake's `stty -echo` turns it off.
        self.echo_on = True
        self.ps1 = "vagrant@fake:~$ "

    def wrote(self, text: str) -> None:
        self.writes.append(text)
        self._launch_reply = None
        # A held END record is released by the next probe write only.
        self._prefix = ""
        if probe_marker(text) is not None:
            self._prefix, self._held_end = self._held_end, ""
        if self.mode == "app":
            if text in self.app_exits_on:
                self.mode = "bash"
                record = self.app_exits(self.app_exits_on[text])
                self._launch_reply = self.app_replies.get(text, "") + record
            elif text == self.app_quit:
                self.mode = "bash"
                self._end_the_app(on_quit=True)
            elif text == "\x03" and self.app_dies_on_interrupt:
                self.mode = "bash"
                self.pending = None
            return
        if self.app_launch is None:
            if text == self.transition:
                self.mode = "zephyr"
            return
        if text == self.app_launch:
            self.mode = "app"
            self.pending = None
            # A bare launch always prints its banner and prompt: app_greets
            # models only the framed launch.
            self._launch_reply = self.app_banner + self.app_prompt
            return
        framed = parse_bash_frame(text) if self.mode == "bash" else None
        if framed is not None and unquoted_body(framed.cmd) + "\n" == self.app_launch:
            self.mode = "app"
            self.pending = framed
            if self.app_greets:
                self._launch_reply = (
                    f"{self._prompt()}{framed.begin}\n{self.app_banner}{self.app_prompt}"
                )
            else:
                self._launch_reply = ""
            return
        if text == self.transition:
            self.mode = "zephyr"

    def _end_the_app(self, *, on_quit: bool) -> str:
        """Leave the app: return the END record it owed (with its newline), or ``""``."""
        framed, self.pending = self.pending, None
        record = "" if framed is None else end_record_for(framed, 0) + "\n"
        if on_quit:
            if self.end_with_probe:
                self._held_end = record
            else:
                self._launch_reply = record or None
        return record

    def app_exits(self, status: int = 0) -> str:
        """The app ends on its own: the shell is back, and the END record it owed is returned.

        The text is what the console prints for it (the record and its
        newline), for a test to feed the stream; ``""`` for a bare launch.
        """
        framed, self.pending = self.pending, None
        self.mode = "bash"
        self._app_exited = True
        return "" if framed is None else end_record_for(framed, status) + "\n"

    def reply(self) -> str | None:
        """What the console prints in answer to the LAST write, or None."""
        if not self.writes or self._blocked:
            return None
        text = self.writes[-1]
        if self._launch_reply is not None:
            return self._launch_reply or None
        if self.mode == "app":
            return self._app_reply(text)
        if self.mode != "bash":
            return self._zephyr_reply(text)
        reply = self._bash_reply(text)
        return None if reply is None else self._prefix + reply

    def _app_reply(self, text: str) -> str | None:
        """The application answers its own launch line with its prompt, and nothing else.

        Anchored on the exact launch bytes for the same reason the two shell
        dialects are: an app that printed its prompt in answer to anything
        would confirm an ``AppShell`` that never actually started, which is
        precisely the failure ``AppShellTimeoutError`` exists to report. The
        application models no commands of its own — ``cmd()`` is not what the
        session-setup tests here are about — and the quit line is answered by
        BASH, because by the time it is read the app has already exited and
        ``AppShell._exit`` is probing the shell underneath.
        """
        if text == self.app_launch:
            return self.app_prompt
        answer = self.app_replies.get(text)
        return None if answer is None else answer + self.app_prompt

    def _bash_reply(self, text: str) -> str | None:
        if self.menu:
            return None
        if (framed := parse_bash_frame(text)) is not None:
            self.commands.append(("bash", framed.cmd))
            output, status = self.replies.get(framed.cmd, (f"bash:{framed.cmd}", 0))
            return f"{self._prompt()}{framed.begin}\n{output}\n{end_record_for(framed, status)}\n"
        marker = probe_marker(text)
        if marker is not None and marker.endswith(RECOVER_SUFFIX):
            # The resync probe names the user after the status; the
            # recovery probe stops at the status.
            if "$(id -un)" not in text:
                return f"{self._prompt()}{marker}0__\n"
            user = replay(self.writes, user=self.user).user
            return f"{self._prompt()}{marker}0__{user}__\n"
        if marker is not None and marker.endswith(READY_SUFFIX):
            return self._bash_handshake_reply(text, marker)
        if self._app_exited and marker is None and text.endswith("\n"):
            # A line meant for the app that is gone, read by the shell.
            if text in self.stray_blocks:
                self._blocked = True
                return None
            return f"bash:{text}{self.ps1}"
        return None

    def _prompt(self) -> str:
        """``PS1``, which a shell prints before output once echo is off.

        Empty while echo is on: there the prompt is followed by the ECHOED
        command line, which ends in its own newline, so the output that
        matters still starts a line of its own.
        """
        return "" if self.echo_on else self.ps1

    def _bash_handshake_reply(self, payload: str, ready: str) -> str:
        """Answer the readiness payload the way a real bash terminal would.

        Echo on (the first handshake): the typed line comes back, newline and
        all. Echo off (frame entry after a session-setup hook): nothing is
        echoed and the pending prompt leads the line instead — so the marker
        begins a line only if the payload itself printed one.

        What the payload prints is READ OFF THE PAYLOAD, clause by clause,
        rather than recognised as a known string: every bare ``echo`` ahead of
        the marker's own clause emits an empty line, exactly as the shell
        would. A dialect that reaches a line start by some other rendering is
        then free to differ here without going red for a non-defect, and a
        dialect that reaches none still produces the bed's ``PS1READY``.
        """
        lead = payload.rstrip("\r\n") + "\r\n" if self.echo_on else self._prompt()
        printed = self._printed_before(payload)  # read before the payload's own changes
        self.echo_on = False  # the payload's own `stty -echo`
        return f"{lead}{printed}{ready}\r\n"

    def _printed_before(self, payload: str) -> str:
        """What the clauses preceding the marker's clause print, on an ``onlcr`` terminal.

        One empty line per bare ``echo``, and the terminal-mapping calibration
        line as a default Linux tty returns it, so a session on this fake
        measures ``onlcr``; and the settings save's record, where the payload
        carries one and this shell has ``stty -g``. The marker's clause is the
        one carrying the probe variable's expansion; the anchor's assignment, the history prefix and
        the trailing ``unset`` print nothing.
        """
        # A clause's `|| :` only ignores its failure; it prints what the bare clause does.
        clauses = [c.strip().removesuffix(" || :") for c in payload.split(";")]
        expansion = "$" + _PROBE_VAR
        at = next((i for i, c in enumerate(clauses) if expansion in c), len(clauses))
        before = clauses[:at]
        settings = FOUND_SETTINGS if self.echo_on else CHANGED_SETTINGS
        printed = {
            "echo": "\r\n",
            CALIBRATION_COMMAND: "X\r\r\nY\r\nZ\rW\tT\r\n",
        }
        save = f"$({SAVED_SETTINGS_PROBE})"
        record = settings if self.has_stty_g else ""
        return "".join(
            f"{c.removeprefix('echo ').removesuffix(save)}{record}\r\n"
            if c.startswith("echo ") and c.endswith(save)
            else printed.get(c, "")
            for c in before
        )

    def _zephyr_reply(self, text: str) -> str | None:
        if (m := _ZEPHYR_FRAME_RE.search(text)) is not None:
            self.commands.append(("zephyr", m.group(2)))
            # The bytes the recorded Zephyr UART shell sends (the model in
            # tests/unit/host/shell_transcripts/README.md): CRLF line endings,
            # a coloured prompt after each line, rejected markers in red.
            prompt, red, reset = "\x1b[1;32muart:~$ \x1b[m", "\x1b[1;31m", "\x1b[m"
            return (
                f"{red}{m.group(1)}: command not found\r\n{reset}{prompt}\r\n"
                f"zephyr:{m.group(2)}\r\n{prompt}\r\n0\r\n{prompt}\r\n"
                f"{red}{m.group(3)}: command not found\r\n{reset}{prompt}\r\n"
            )
        if (m := _ZEPHYR_RECOVER_RE.search(text)) is not None:
            return f"{m.group(1)}: command not found\n"
        if (m := _ZEPHYR_READY_RE.search(text)) is not None:
            return f"{m.group(1)}: command not found\n"
        return None


class DialectSession(ShellSession):
    """A ShellSession driven by a :class:`DialectShell`."""

    def __init__(self, shell: DialectShell, **kw) -> None:
        super().__init__(**kw)
        self.shell = shell
        self.opens = 0
        self.closed = False

    async def open_transport(self) -> None:
        self.opens += 1

    async def write_transport(self, data: str | SecretStr) -> None:
        self.shell.wrote(reveal(data))  # what the transport writes

    async def _take_unread(self) -> str:
        return ""

    async def read_transport_until(self, pattern: re.Pattern[str]) -> str:
        reply = self.shell.reply()
        if reply is None or pattern.search(reply) is None:
            raise asyncio.TimeoutError("the console has nothing matching to say")
        return reply

    async def close(self) -> None:
        self.closed = True
        self._alive = False
        self._initialized = False


class DialectStreamSession(_PatternReaderTransport, DialectSession):
    """A :class:`DialectSession` that reads one persistent stream, as a real session does.

    The shell's answer to each write is queued as one chunk and a read takes
    from the session's :class:`~otto.host.output_codec.PatternReader`, so a
    match is consumed and what lies past it stays for the next read. A read
    with nothing queued fails at once (a console gone silent), unless
    :attr:`block_when_silent` makes it wait until cancelled, and
    :meth:`lose_transport` ends the stream after what was already queued.
    """

    def __init__(self, shell: DialectShell, **kw: Any) -> None:
        super().__init__(shell, **kw)
        self._chunks: deque[str] = deque()
        self._lost = False
        self.block_when_silent = False
        """Wait (until cancelled) on a read with nothing to deliver, rather than failing it."""
        self.blocked = asyncio.Event()
        """Set when a read began waiting under :attr:`block_when_silent`."""
        self.on_write: Callable[[str], Awaitable[None]] | None = None
        """Awaited with each write before the shell sees it; what it raises is the write's."""
        self._reader = PatternReader(self._next_chunk)

    def feed(self, text: str) -> None:
        """Queue *text* as one chunk of what the console prints."""
        self._chunks.append(text)

    def lose_transport(self) -> None:
        """End the stream: what is queued is still delivered, then a read sees end of stream."""
        self._lost = True

    async def _next_chunk(self) -> bytes:
        if self._chunks:
            return self._chunks.popleft().encode()
        if self._lost:
            return b""
        if self.block_when_silent:
            self.blocked.set()
            await asyncio.Event().wait()
        raise asyncio.TimeoutError("the console has nothing to say")

    # The base's own read_transport_until, not DialectSession's: this stream's
    # reads go through its read_transport_match, exactly.
    read_transport_until = ShellSession.read_transport_until

    async def write_transport(self, data: str | SecretStr) -> None:
        text = reveal(data)
        if self.on_write is not None:
            await self.on_write(text)
        self.shell.wrote(text)
        if self._lost:
            return
        reply = self.shell.reply()
        if reply is not None:
            self.feed(reply)

    async def read_transport_match(self, *, pattern: re.Pattern[str]) -> ReadMatch:
        assert self._reader is not None
        return await self._reader.read_transport_match(pattern)


async def opened_stream_session(
    shell: DialectShell | None = None, *, session_id: str | None = None, **session_kw: Any
) -> DialectStreamSession:
    """A :class:`DialectStreamSession` over *shell*, opened and handshaken.

    *session_kw* reaches ``ShellSession.__init__`` (``terminal=``, ``command_frame=``).
    *session_id* fixes the id the session mints its markers from (hex, as a
    minted one is), for a test whose input must hit chosen characters of them.
    """
    if session_id is None:
        session = DialectStreamSession(shell or DialectShell(), **session_kw)
    else:
        minted = SimpleNamespace(uuid4=lambda: SimpleNamespace(hex=session_id))
        with mock.patch.object(session_module, "uuid", minted):
            session = DialectStreamSession(shell or DialectShell(), **session_kw)
    await session._ensure_initialized()
    return session
