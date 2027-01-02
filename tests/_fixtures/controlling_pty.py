"""Start a program on a fresh pty that is its CONTROLLING terminal, and stop it again.

The one spawner for every test that needs a real terminal: the PTY e2e driver
(``tests/e2e/host/_pty_driver.py``) and the interactive shells of
``tests/_fixtures/interactive_shell.py``. A controlling terminal matters
twice over: the kernel delivers SIGWINCH and job-control signals only to its
foreground process group, and a job-control shell without one complains and
behaves unlike a login shell.
"""

import contextlib
import fcntl
import os
import struct
import subprocess
import sys
import termios
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from otto.utils import WaitTimeoutError, wait_for
from scripts.process_group import process_state, session_members, signal_group

# setsid() alone (start_new_session=True) leaves the child with NO controlling
# terminal: an inherited slave fd never acquires one. This shim runs AFTER exec
# in a fresh interpreter (a preexec_fn would run between fork and exec, where a
# lock held by any other thread deadlocks — PLW1509), makes the slave (fd 0)
# the session's controlling terminal, then execs the program in place: same
# pid, so wait() and the group kill reach the program itself. -S skips site
# processing for the shim only; the program sees the environment unchanged.
_CTTY_SHIM = (
    "import fcntl, os, sys, termios; "
    "fcntl.ioctl(0, termios.TIOCSCTTY, 0); "
    "os.execvp(sys.argv[1], sys.argv[1:])"
)

_REAP_TIMEOUT = 5.0
"""How long a SIGKILLed program gets to be reaped; past it something else is wrong."""


def _groups_of(pids: "list[int]") -> "set[int]":
    """The process groups *pids* are in now; a pid already gone is left out."""
    groups = set()
    for pid in pids:
        with contextlib.suppress(ProcessLookupError):
            groups.add(os.getpgid(pid))
    return groups


def _running(pids: "list[int]") -> "list[int]":
    """Those of *pids* that can still run: not gone, not a zombie (a zombie writes nothing)."""
    return [pid for pid in pids if process_state(pid) not in (None, "Z")]


def set_winsize(fd: int, cols: int, rows: int) -> None:
    """Set the terminal size on *fd*, either side of the pty."""
    # struct winsize { unsigned short ws_row, ws_col, ws_xpixel, ws_ypixel; }
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))


@dataclass
class ControllingPty:
    """A program running on a pty it controls, and the controller side of that pty."""

    proc: "subprocess.Popen[bytes]"
    controller: int
    _pty_open: bool = field(default=True, init=False, repr=False)
    """False once the controller is closed: a second stop must not close an fd reused since."""

    def foreground_group(self) -> int:
        """The terminal's foreground process group; 0 when there is none (no ctty, or no leader)."""
        return os.tcgetpgrp(self.controller)

    def close(self, *, before_closing: "Callable[[], None] | None" = None) -> None:
        """Kill every group the program's session holds, reap the program, close the pty.

        A job-control shell runs each job in a group of its own, so the
        program's group alone would miss them: the foreground job, and a job
        no longer in the foreground, such as a work shell typed its ``exit``
        a moment ago, still saving its history into a directory the caller
        is about to remove. Every group in the program's session is signalled
        (:func:`session_members`), and ``close`` returns only once none of
        them can run again: the program reaped, the rest gone or zombies.
        Where ``/proc`` is absent it is :meth:`hang_up`.

        *before_closing*, when given, runs once the program is stopped and
        before the controller is closed, whatever the stop raised: a caller
        reads there what the program wrote before it died.
        """
        self._stop(
            _groups_of(session_members(self.proc.pid)), drain=True, before_closing=before_closing
        )  # sid == pid

    def disconnect(self) -> None:
        """Close the controller and signal nothing, as a lost connection does.

        What ends then is what the kernel's own hang-up reaches. The program
        is not reaped: call :meth:`close` afterwards.
        """
        self._pty_open = False
        os.close(self.controller)

    def hang_up(self) -> None:
        """Kill the program's group and its foreground job's, reap the program, close the pty.

        What a terminal's hangup reaches, as a server closing a channel does:
        a job the shell left in the background outlives it (until
        :meth:`close`, which stops the whole session).
        """
        self._stop(set(), drain=False)

    def _stop(
        self,
        groups: "set[int]",
        *,
        drain: bool,
        before_closing: "Callable[[], None] | None" = None,
    ) -> None:
        """Kill *groups*, the program's and the foreground's, reap the program, close the pty.

        A group is signalled only when it is a real group other than this
        process's: ``tcgetpgrp`` answers 0 once the session leader has exited,
        and ``killpg(0)`` would signal the caller's own group, the test run.
        With *drain*, the program's session must also hold nothing that can
        run once it is reaped.

        A program that is not reaped, or (with *drain*) a session member that
        is not gone, within :data:`_REAP_TIMEOUT` raises
        :class:`subprocess.TimeoutExpired` or
        :class:`~otto.utils.WaitTimeoutError`, but only when no exception is
        already propagating. Called from a context manager's exit (or a
        ``finally``) while the test's own failure is in flight, the timeout is
        suppressed so that failure is the one reported.
        """
        failing = sys.exc_info()[1] is not None
        sid = self.proc.pid  # start_new_session: the program leads its session and its group
        try:
            if self._pty_open:
                with contextlib.suppress(OSError):
                    groups.add(self.foreground_group())
            if self.proc.poll() is None:
                groups.add(sid)
            for pgid in sorted(groups):
                if pgid > 0 and pgid != os.getpgrp():
                    signal_group(pgid)
            try:
                self.proc.wait(timeout=_REAP_TIMEOUT)
                if drain:
                    wait_for(
                        lambda: not _running(session_members(sid)),
                        _REAP_TIMEOUT,
                        interval=0.01,
                        on_timeout=lambda: (
                            f"session {sid} still runs {_running(session_members(sid))}"
                        ),
                    )
            except (subprocess.TimeoutExpired, WaitTimeoutError):
                if not failing:
                    raise
        finally:
            if self._pty_open:
                try:
                    if before_closing is not None:
                        before_closing()
                finally:
                    self._pty_open = False
                    with contextlib.suppress(OSError):
                        os.close(self.controller)


def spawn_on_controlling_pty(
    argv: list[str],
    *,
    env: dict[str, str],
    cwd: "Path | str | None" = None,
    onlcr: "bool | None" = None,
    cols: "int | None" = None,
    rows: "int | None" = None,
) -> ControllingPty:
    """Start *argv* on a fresh pty that becomes its controlling terminal.

    *argv[0]* is resolved on *env*'s ``PATH``. The terminal is configured
    before the program exists, so it inherits the settings the way a login
    shell inherits a console's: *onlcr* sets or clears ``onlcr`` (``None``
    leaves the default), and *cols* with *rows* set the size.
    """
    controller, terminal = os.openpty()
    try:
        if onlcr is not None:
            attrs = termios.tcgetattr(terminal)
            attrs[1] = attrs[1] | termios.ONLCR if onlcr else attrs[1] & ~termios.ONLCR
            termios.tcsetattr(terminal, termios.TCSANOW, attrs)
        if cols is not None and rows is not None:
            set_winsize(terminal, cols, rows)
        proc = subprocess.Popen(
            [sys.executable, "-S", "-c", _CTTY_SHIM, *argv],
            stdin=terminal,
            stdout=terminal,
            stderr=terminal,
            start_new_session=True,
            cwd=None if cwd is None else str(cwd),
            env=env,
            close_fds=True,
        )
    except BaseException:
        os.close(controller)
        raise
    finally:
        os.close(terminal)
    return ControllingPty(proc, controller)
