"""The terminal ``login`` bridges: facades for the ``os`` and ``sys`` of ``otto.host.interact``.

``login`` reads the person's keyboard from descriptor 0, in a reader thread of
otto's own (``interact._spawn_stdin_reader``: ``select`` on descriptor 0 with a
0.1 s timeout, then ``os.read(0)``), writes the screen to descriptor 1, and asks
``sys.stdin`` whether it is a terminal. Nothing here touches the process's real
descriptors, and nothing depends on what descriptor 0 is:

* ``sys.stdin`` answers what a pipe on stdin answers: not a terminal, fileno 0;
  so the terminal leg (raw mode, window-size forwarding) does not run, as it
  does not for a real login whose stdin is a pipe. A note says so.
* ``os.write(1, ...)`` is the screen, recorded; its size is :data:`TERMINAL_SIZE`.
* the reader is stood in: ``interact._spawn_stdin_reader`` is replaced by a
  function that hands the bridge's own queue the person's lines, one chunk per
  line, then ``None`` (end of input), as otto's thread does, with no thread,
  no ``select`` and no ``os.read``. A note says so. So the loop never waits on
  an executor job, and no real-time poll is made.

Any other attribute of ``os`` or ``sys`` the bridge reaches is a harness fault.

What the person types is the call's: a recipe sets it with :func:`keyboard`
before it calls ``login``.
"""

import asyncio
import contextlib
import os as _os
import sys as _sys
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from ._install import Patch
from ._ledger import Ledger
from ._record import Recorder, register_steps
from ._world import World

CHANNEL = "terminal"
"""The channel the person's side of the bridge is recorded on."""

STEPS = ("terminal-typed", "terminal-end-of-input", "terminal-shown", "terminal-said")

NOT_A_TTY = "stdin is not a tty"
"""Why the terminal leg did not run: a pipe on stdin answers ``isatty()`` with ``False``."""

SKIPPED = ("raw mode", "window-size forwarding on SIGWINCH")
"""What the bridge does only when stdin is a terminal (``interact._run_bridge``)."""

MOST_POLLS = 1000
"""Loop turns the keyboard waits for the bridge to take a line: it takes one in a few."""

TERMINAL_SIZE = (80, 24)
"""The scripted terminal's size, columns and rows: what ``interactive_terminal_size`` answers
here. It is the size a login with no terminal gets (``otto._terminal._LOGIN_FALLBACK``)."""

READER_BYPASSED = (
    "interact._spawn_stdin_reader: its executor thread, select.select([0]) with a 0.1 s "
    "timeout, os.read(0, 4096), and the shutdown flag's poll with the None it pushes on "
    "shutdown; the bridge sets shutdown in its finally and cancels both pumps with no await "
    "between (interact._run_bridge), and the thread's None comes by call_soon_threadsafe, "
    "so no pump can read it and no row can change"
)
"""The otto code the stood-in reader replaces; what it keeps is the bridge's own queue."""


class _AtPrompt:
    """What a person waits for before typing: a shell at its prompt."""

    def __repr__(self) -> str:
        return "AT_PROMPT"


AT_PROMPT = _AtPrompt()
"""Wait until the screen, since the line before, ends with the prompt an interactive shell of
the call is at (``Shell.prompt``). Never a named user's prompt: the record says as whom a
line was taken."""


@dataclass(frozen=True)
class Key:
    """One line the person types."""

    text: str
    """The line, without its newline. A password is written as itself; the record names it."""
    after: "str | _AtPrompt" = ""
    """Text the screen must have shown since the line before was typed (``""``: nothing),
    or :data:`AT_PROMPT`."""
    again: "str | _AtPrompt | None" = None
    """Type the line again each time the screen shows this after it, while the session goes
    on (``None``: once). A person typing ``exit`` until the session ends waits for a shell's
    prompt between two."""
    most: int = 1
    """How many times the line is typed at most; the session still going on after that is
    a harness fault (a person does not type it forever)."""


class Terminal:
    """The person at the terminal of one call: a scripted keyboard and a recorded screen.

    A line is typed once the bridge has taken the line before off its queue
    (so two lines never reach it as one chunk) and the screen has shown what
    the line waits for. The end of input follows the last line on the same
    terms, waiting for :attr:`end_after`; with ``None`` input never ends, and
    the session ends only by the remote closing it.
    """

    def __init__(self, recorder: Recorder, ledger: Ledger) -> None:
        self.recorder = recorder
        self.ledger = ledger
        self.keys: list[Key] | None = None
        self.end_after: str | _AtPrompt | None = ""
        self.started = False
        """Whether a bridge asked about stdin: ``login`` got as far as the terminal."""
        self.answers: list[list[str]] = []
        """Each line typed, with what the screen showed after it, until the next."""
        self._queue: asyncio.Queue | None = None
        self._ended = False
        self.finished = False
        """Set by the recipe once ``login`` returned: the session ended."""
        self._typed_times = 0
        """How many times the line at the head of :attr:`keys` was typed."""
        self._polls = 0
        """Consecutive looks at a queue the bridge has not emptied (:data:`MOST_POLLS`)."""
        self._shown = ""
        """What the screen showed since the last line was typed."""

    # --- what a recipe calls ---

    def type_lines(self, keys: tuple[Key, ...], end_after: "str | _AtPrompt | None") -> None:
        """Set what the person types at this call's ``login``."""
        if self.keys is not None:
            raise self.ledger.fault("terminal", "the keyboard is set twice in one call")
        self.keys = list(keys)
        self.end_after = end_after

    # --- what the facades call ---

    def start(self) -> None:
        """The bridge asked about stdin."""
        if self.started:
            return
        if self.keys is None:
            raise self.ledger.fault("terminal", "login was called with no keyboard set")
        self.started = True
        self.recorder.note("terminal-leg-skipped", answer=NOT_A_TTY, skipped=list(SKIPPED))

    def spawn_reader(
        self, loop: asyncio.AbstractEventLoop, queue: asyncio.Queue, shutdown: Any
    ) -> "asyncio.Future[None]":
        """Stand in for ``_spawn_stdin_reader``: the person types into the bridge's queue.

        Returns a finished future: there is no thread for the bridge to join.
        """
        with self.ledger.guarded("terminal reader"):
            if not self.started or self._queue is not None:
                raise self.ledger.fault("terminal", "the stdin reader was spawned out of turn")
            self.recorder.note("stdin-reader-stood-in", bypassed=READER_BYPASSED)
            self._queue = queue
            done: asyncio.Future[None] = loop.create_future()
            done.set_result(None)
            loop.call_soon(self._advance)
            return done

    def size(self, *args: Any, **kwargs: Any) -> Any:
        """``interactive_terminal_size()`` as the bridge calls it, with no argument."""
        if args or kwargs:
            raise self.ledger.fault("terminal", f"interactive_terminal_size{args!r} not modelled")
        return _os.terminal_size(TERMINAL_SIZE)

    def show(self, fd: int, data: bytes) -> int:
        """``os.write``: descriptor 1 is the screen."""
        if fd != 1:
            raise self.ledger.fault("terminal", f"os.write({fd}) is not modelled")
        with self.ledger.guarded("terminal screen"):
            text = bytes(data).decode("utf-8", "replace")
            self.recorder.step("terminal-shown", channel=CHANNEL, text=text)
            self._shown += text
            if self.answers:
                self.answers[-1][1] += text
            self._advance()
        return len(data)

    def said(self, text: str) -> None:
        """What otto wrote to ``sys.stderr``: its own status lines to the person."""
        self.recorder.step("terminal-said", channel=CHANNEL, text=text)

    def check_done(self) -> None:
        """At ``installed()``'s exit: a bridge that ran with lines unsent, or an end of input
        never reached, is a fault naming what the person was still waiting for."""
        if not self.started or self.keys is None:
            return
        if not self.keys and self.end_after is None and not self.finished:
            last = self.answers[-1][0] if self.answers else None
            self.ledger.fault(
                "terminal",
                f"the session went on after the last line ({last!r}) and the "
                "person ends no input: only the remote closing it can end it",
            )
        elif self.keys and self._typed_times:
            key = self.keys[0]
            if not self.finished:
                self.ledger.fault(
                    "terminal",
                    f"the session went on after {key.text!r} was typed {self._typed_times} "
                    f"time(s); typing it again waits for {key.again!r} on the screen",
                )
        elif self.keys:
            key = self.keys[0]
            self.ledger.fault(
                "terminal", f"{key.text!r} was never typed: the screen never showed {key.after!r}"
            )
        elif self.end_after is not None and not self._ended:
            self.ledger.fault(
                "terminal", f"input never ended: the screen never showed {self.end_after!r}"
            )

    # --- inside ---

    def _showed(self, awaited: "str | _AtPrompt") -> bool:
        """Whether the screen showed *awaited* since the last line: a text anywhere in it,
        or, for :data:`AT_PROMPT`, the screen ENDS with the prompt (``Shell.prompt``, as
        the terminal shows it) of an interactive shell of the call now at its prompt.

        Any shell's, never a named user's. Two shells at the same prompt text (the same
        user in the same directory) cannot be told apart by the screen: a known limit.
        """
        if isinstance(awaited, _AtPrompt):
            prompts = [s.prompt for s in self.recorder.shells if s.interactive]
            return any(p and self._shown.endswith(p) for p in prompts)
        return awaited in self._shown

    def _advance(self) -> None:
        """Type the next line, or end input after the last, once both conditions hold."""
        queue = self._queue
        if self.finished or self.keys is None or queue is None or self._ended:
            return
        if not queue.empty():
            # The bridge has not taken the last line yet: look again once it has. A ready
            # callback keeps the virtual clock from jumping, so the looks are bounded.
            self._polls += 1
            if self._polls > MOST_POLLS:
                raise self.ledger.fault(
                    "terminal", f"the bridge never took the typed line after {MOST_POLLS} looks"
                )
            asyncio.get_running_loop().call_soon(self._advance)
            return
        self._polls = 0
        with self.ledger.guarded("terminal keyboard"):
            repeating = bool(self.keys) and self._typed_times > 0
            if repeating and self.end_after is not None and self._showed(self.end_after):
                # a repeating line typed at least once: the screen now shows what the person
                # ends input at, so they stop repeating it
                self.keys.pop(0)
                self._typed_times = 0
            if not self.keys:
                if self.end_after is not None and self._showed(self.end_after):
                    self.recorder.step("terminal-end-of-input", channel=CHANNEL)
                    self._ended = True
                    queue.put_nowait(None)
                return
            key = self.keys[0]
            awaited = key.after if not self._typed_times else key.again
            if awaited is None or not self._showed(awaited):
                return
            if self._typed_times >= key.most:
                raise self.ledger.fault(
                    "terminal", f"{key.text!r} typed {key.most} times and the session goes on"
                )
            self._typed_times += 1
            if key.again is None:
                self.keys.pop(0)
                self._typed_times = 0
            self._shown = ""
            self.answers.append([key.text, ""])
            self.recorder.step("terminal-typed", channel=CHANNEL, line=key.text)
            queue.put_nowait((key.text + "\n").encode())
            asyncio.get_running_loop().call_soon(self._advance)


class _Stdin:
    """``sys.stdin`` as a pipe answers: not a terminal, descriptor 0."""

    def __init__(self, terminal: Terminal) -> None:
        self._terminal = terminal

    def isatty(self) -> bool:
        self._terminal.start()
        return False

    def fileno(self) -> int:
        self._terminal.start()
        return 0

    def __getattr__(self, name: str) -> Any:
        raise self._terminal.ledger.fault("terminal", f"sys.stdin.{name} is not modelled")


class _Stderr:
    """``sys.stderr``: otto's status lines, recorded."""

    def __init__(self, terminal: Terminal) -> None:
        self._terminal = terminal
        self._pending = ""

    def write(self, text: str) -> int:
        self._pending += text
        while "\n" in self._pending:
            line, self._pending = self._pending.split("\n", 1)
            self._terminal.said(line)
        return len(text)

    def flush(self) -> None:
        return None

    def __getattr__(self, name: str) -> Any:
        raise self._terminal.ledger.fault("terminal", f"sys.stderr.{name} is not modelled")


class OsFacade:
    """The ``os`` the bridge sees: descriptor 1 is the screen; nothing else is open."""

    devnull = _os.devnull
    """The real value: the bridge's session log falls back to it when no output directory is set."""

    def __init__(self, terminal: Terminal) -> None:
        self._terminal = terminal
        self.environ: dict[str, str] = {}
        """The bridge reads ``TERM`` from it; the harness gives none, so otto asks for ``xterm``."""

    def write(self, fd: int, data: bytes) -> int:
        return self._terminal.show(fd, data)

    def __getattr__(self, name: str) -> Any:
        raise self._terminal.ledger.fault("terminal", f"os.{name} is not modelled")


class SysFacade:
    """The ``sys`` the bridge sees: a stdin that is a pipe, a recorded stderr."""

    platform = _sys.platform

    def __init__(self, terminal: Terminal) -> None:
        self._terminal = terminal
        self.stdin = _Stdin(terminal)
        self.stderr = _Stderr(terminal)

    def __getattr__(self, name: str) -> Any:
        raise self._terminal.ledger.fault("terminal", f"sys.{name} is not modelled")


TERMINAL: Terminal | None = None
"""The terminal of the call in progress; set only while ``installed()`` is in place."""


def current_terminal() -> Terminal:
    """The terminal of the call in progress."""
    if TERMINAL is None:
        raise RuntimeError("the terminal is there only inside installed()")
    return TERMINAL


@contextlib.contextmanager
def keyboard(*keys: Key, end_after: "str | _AtPrompt | None" = "") -> Iterator[None]:
    """What the person types at the next ``login`` of this call, in order; then end of input.

    *end_after* is what the screen must show after the last line before the
    person ends input (``""``: they end it at once; ``None``: they never do, and
    the session must end from the remote side).
    """
    terminal = current_terminal()
    terminal.type_lines(keys, end_after)
    try:
        yield
    finally:
        # login returned or raised: the bridge is over either way, so no "session went on"
        terminal.finished = True


def patches(world: World, recorder: Recorder, ledger: Ledger) -> list[Patch]:
    """Replace ``otto.host.interact``'s ``os``, ``sys`` and stdin reader with the terminal's."""
    from otto.host import interact

    register_steps(*STEPS)
    terminal = Terminal(recorder, ledger)
    return [
        Patch(interact, "os", OsFacade(terminal)),
        Patch(interact, "sys", SysFacade(terminal)),
        Patch(interact, "_spawn_stdin_reader", terminal.spawn_reader),
        Patch(interact, "interactive_terminal_size", terminal.size),
        Patch(_sys.modules[__name__], "TERMINAL", terminal, on_exit=terminal.check_done),
    ]
