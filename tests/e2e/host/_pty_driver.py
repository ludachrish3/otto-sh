"""PTY-backed subprocess driver for end-to-end tests of interactive otto commands.

``InteractiveOttoSession`` spawns ``otto`` as a subprocess with a fresh
pseudo-terminal wired to its stdin/stdout/stderr and set as its controlling
terminal (:func:`tests._fixtures.controlling_pty.spawn_on_controlling_pty`;
without a controlling terminal the kernel delivers resize SIGWINCH to nobody). That
gives the child process a real TTY, so code paths guarded by
``sys.stdin.isatty()`` (raw mode, SIGWINCH forwarding, the stdin worker
thread inside :mod:`otto.host.interact`) run for real under test instead of
being skipped.

``InteractiveOttoSession`` itself runs any otto subcommand that expects an
interactive terminal. Beside it sit the few things every driver of a
``login`` reads: the lines otto's bridge prints when a login opens
(:data:`BANNER`) and when the person leaves it (:data:`DISCONNECTED`), and
:func:`round_trip`, which types a command and waits for its answer as a line.
"""

from __future__ import annotations

import os
import re
import select
import signal
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Protocol

from typing_extensions import Self

from otto.utils import ESCAPE_SEQUENCE
from tests._fixtures.controlling_pty import ControllingPty, set_winsize, spawn_on_controlling_pty
from tests.e2e._otto_subprocess import CHECKOUT_ROOT, OTTO_BIN, otto_subprocess_env


def output_line(text: str) -> re.Pattern[bytes]:
    """A line a shell printed that is exactly *text*: at the start of a line, then the line's
    end. A shell may colour it: terminal escape sequences may come before and after *text*.

    Never the echo of the command that printed it, when that command starts
    with a word of its own (``echo``, ``printf``): the echo carries *text*
    after that word, not at the start of a line.
    """
    escapes = rb"(?:" + ESCAPE_SEQUENCE.encode("ascii") + rb")*"
    return re.compile(rb"[\r\n]" + escapes + re.escape(text.encode()) + escapes + rb"\r?\n")


class Typed(Protocol):
    """A terminal a test types into and reads: :class:`InteractiveOttoSession`, or a wrapper."""

    def sendline(self, line: str) -> None:
        """Type *line* and Enter."""
        ...

    def expect(self, pattern: "bytes | re.Pattern[bytes]", *, timeout: float) -> bytes:
        """Read until *pattern*; what was read through it."""
        ...


BANNER = b"[otto] interactive session with"
"""What a login prints when its bridge opens (:mod:`otto.host.interact`)."""

DISCONNECTED = b"[otto] disconnected from"
"""What a login prints once its bridge has closed (:mod:`otto.host.interact`)."""


def round_trip(session: Typed, command: str, answer: str, *, timeout: float) -> bytes:
    """Type *command* once and wait for *answer* as a line of its own; what was read.

    The answer is told from the echo by :func:`output_line`, so *command* must
    start with a word of its own. The command is typed once: the caller waits
    for the shell to be reading first. Raises :class:`TimeoutError`, whose
    message carries every byte read, if *timeout* passes with no answer.
    """
    session.sendline(command)
    return session.expect(output_line(answer), timeout=timeout)


class InteractiveOttoSession:
    """Spawn an ``otto`` subprocess on a fresh PTY and drive its I/O.

    Example::

        with InteractiveOttoSession(
            ["-l", "unix", "host", "test1", "login"],
            xdir=tmp_path / "xdir",
        ) as sess:
            sess.expect(b"Press Ctrl+] to disconnect", timeout=10)
            sess.sendline("echo hello")
            sess.expect(b"hello", timeout=5)
            sess.disconnect()
            assert sess.wait(timeout=10) == 0

    ``program`` replaces the ``otto`` binary as what runs *argv* (a wrapper
    that runs otto's entry point in a process it instruments). ``tee`` is
    called with every chunk read off the PTY, whichever method read it, so a
    caller keeps the whole stream however much :meth:`expect` consumed.
    """

    _ESCAPE_BYTE = b"\x1d"  # Ctrl+] — matches interact._ESCAPE_BYTE

    def __init__(
        self,
        argv: list[str],
        *,
        xdir: Path,
        cols: int = 80,
        rows: int = 24,
        roots: Path | None = None,
        extra_env: dict[str, str] | None = None,
        program: Sequence[str] | None = None,
        tee: Callable[[bytes], None] | None = None,
    ) -> None:
        self._program = None if program is None else list(program)
        prefix = [str(OTTO_BIN)] if self._program is None else self._program
        self._argv = [*prefix, *argv]
        self._tee = tee
        self._xdir = Path(xdir)
        self._cols = cols
        self._rows = rows
        self._roots = roots
        self._extra_env = extra_env
        self._master_fd: int | None = None
        self._pty: ControllingPty | None = None
        self._buf = bytearray()

    def __enter__(self) -> Self:
        # The spawner's ctty shim makes exec failures surface as a traceback on the
        # PTY (Popen itself always succeeds — python exists), which reads as
        # an expect() timeout three layers from the cause. Name the one
        # recurring shape up front instead.
        if self._program is None and not os.access(OTTO_BIN, os.X_OK):
            raise RuntimeError(
                f"otto binary missing or not executable at {OTTO_BIN} — "
                "run `uv sync` in this worktree"
            )
        self._xdir.mkdir(parents=True, exist_ok=True)

        # ``roots=None`` omits ``OTTOPATH`` (this driver has no default
        # project); TERM is inherited so the child sees the same terminal type
        # the suite runs under (the root conftest pins it to ``dumb``).
        env = otto_subprocess_env(
            xdir=self._xdir,
            roots=self._roots,
            term=os.environ.get("TERM", "xterm"),
            extra_env=self._extra_env,
        )
        self._pty = spawn_on_controlling_pty(
            self._argv, env=env, cwd=CHECKOUT_ROOT, cols=self._cols, rows=self._rows
        )
        self._master_fd = self._pty.controller
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def close(self, *, final_read_s: float = 0.0) -> None:
        """Stop the child's whole session and close the PTY; a second call does nothing.

        With *final_read_s*, once the child is stopped and before the PTY is
        closed, what it wrote since the last read is read for up to that many
        seconds, so the tee receives every byte the child wrote.
        """
        if self._pty is None:
            return
        final_read = None if final_read_s <= 0 else (lambda: self._read_rest(final_read_s))
        try:
            self._pty.close(before_closing=final_read)
        finally:
            self._master_fd = None
            self._pty = None

    def _read_rest(self, timeout: float) -> None:
        """Read until end of file or *timeout* seconds, each chunk to the buffer and the tee."""
        deadline = time.monotonic() + timeout
        while (remaining := deadline - time.monotonic()) > 0:
            try:
                chunk = self._read_chunk(remaining)
            except (OSError, ValueError):
                return
            if not chunk:
                return

    # ------------------------------------------------------------------
    # I/O helpers
    # ------------------------------------------------------------------

    def send(self, data: bytes) -> None:
        """Write raw bytes to the child's stdin."""
        assert self._master_fd is not None
        os.write(self._master_fd, data)

    def sendline(self, line: str) -> None:
        """Send a text line terminated with ``\\r`` (what a TTY sends on Enter)."""
        self.send(line.encode("utf-8") + b"\r")

    def disconnect(self) -> None:
        """Send the Ctrl+] escape that ends an :mod:`otto.host.interact` session."""
        self.send(self._ESCAPE_BYTE)

    def terminate(self) -> None:
        """Send SIGTERM to the child's process group, which it leads."""
        assert self._pty is not None
        os.killpg(self._pty.proc.pid, signal.SIGTERM)

    @property
    def foreground_pgid(self) -> int:
        """The slave tty's foreground process group — 0 when the child has NO ctty.

        The load-bearing precondition for :meth:`resize`: the kernel delivers
        SIGWINCH only to the controlling terminal's foreground process group,
        so a child that never acquired this PTY as its controlling terminal
        (the pre-shim driver's permanent state) receives nothing, ever.
        """
        assert self._pty is not None
        return self._pty.foreground_group()

    def resize(self, cols: int, rows: int) -> None:
        """Resize the PTY. The kernel delivers SIGWINCH to the child session."""
        assert self._master_fd is not None
        self._cols = cols
        self._rows = rows
        set_winsize(self._master_fd, cols, rows)

    def expect(
        self,
        pattern: bytes | re.Pattern[bytes],
        *,
        timeout: float,
    ) -> bytes:
        """Read from the PTY until ``pattern`` appears in the accumulated buffer.

        Returns everything read up to and including the first match. Raises
        :class:`TimeoutError` with the full accumulated buffer in the message
        if ``timeout`` elapses first — helpful for diagnosing flaky e2e runs.
        """
        assert self._master_fd is not None
        deadline = time.monotonic() + timeout
        compiled = pattern if isinstance(pattern, re.Pattern) else re.compile(re.escape(pattern))

        while True:
            match = compiled.search(self._buf)
            if match:
                consumed = bytes(self._buf[: match.end()])
                del self._buf[: match.end()]
                return consumed

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(
                    f"Timed out waiting for {compiled.pattern!r} after {timeout}s.\n"
                    f"Buffer so far ({len(self._buf)} bytes):\n"
                    f"{bytes(self._buf)!r}"
                )

            try:
                chunk = self._read_chunk(remaining)
            except (OSError, ValueError) as exc:
                raise TimeoutError(
                    f"select() failed while waiting for {compiled.pattern!r}: {exc}"
                ) from exc
            if chunk is None:
                continue
            if not chunk:
                # EOF: give any buffered bytes one last chance to match.
                match = compiled.search(self._buf)
                if match:
                    consumed = bytes(self._buf[: match.end()])
                    del self._buf[: match.end()]
                    return consumed
                raise TimeoutError(
                    f"Child closed the PTY before {compiled.pattern!r} appeared.\n"
                    f"Buffer so far ({len(self._buf)} bytes):\n"
                    f"{bytes(self._buf)!r}"
                )

    def drain(self, duration: float = 0.2) -> bytes:
        """Read everything available within ``duration`` seconds. For diagnostics."""
        assert self._master_fd is not None
        deadline = time.monotonic() + duration
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            if not self._read_chunk(remaining):
                break
        out = bytes(self._buf)
        self._buf.clear()
        return out

    def read_to_eof(self, timeout: float) -> bytes:
        """Read until the child side of the PTY is closed, within ``timeout`` seconds.

        Returns everything read and not yet consumed by :meth:`expect`, and
        consumes it. Raises :class:`TimeoutError` with that text if the
        terminal is still open when ``timeout`` elapses: something on it (the
        child, or a process it left behind) is still writing or waiting.
        """
        assert self._master_fd is not None
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(
                    f"The PTY was still open after {timeout}s.\n"
                    f"Buffer so far ({len(self._buf)} bytes):\n"
                    f"{bytes(self._buf)!r}"
                )
            if self._read_chunk(remaining) == b"":
                break
        out = bytes(self._buf)
        self._buf.clear()
        return out

    def _read_chunk(self, timeout: float) -> bytes | None:
        """Read what the PTY has within ``timeout``: the one read every other reader goes through.

        Returns the chunk read, already added to the buffer and handed to the
        tee; ``b""`` at end of file (a closed child side reads as an
        ``OSError`` on Linux); None when nothing arrived in time. A failing
        ``select`` raises.
        """
        assert self._master_fd is not None
        readable, _, _ = select.select([self._master_fd], [], [], timeout)
        if not readable:
            return None
        try:
            chunk = os.read(self._master_fd, 4096)
        except OSError:
            return b""
        if chunk:
            self._buf.extend(chunk)
            if self._tee is not None:
                self._tee(chunk)
        return chunk

    def wait(self, timeout: float) -> int:
        """Wait for the child to exit and return its exit code."""
        assert self._pty is not None
        return self._pty.proc.wait(timeout=timeout)

    @property
    def pid(self) -> int:
        assert self._pty is not None
        return self._pty.proc.pid
