"""Run a program to its end with stdout and stderr each on a pty or not a terminal.

The one runner for tests that put a child's output streams on ptys of a given
size (a terminal width probe, say) without making either its controlling
terminal: for that, see :mod:`tests._fixtures.controlling_pty`.
"""

import os
import select
import subprocess
from pathlib import Path
from typing import NamedTuple

from otto.utils import WaitTimeoutError, wait_for
from scripts.process_group import UndrainedError, drain_after_kill
from tests._fixtures.controlling_pty import set_winsize

RUN_TIMEOUT = 120.0
"""Seconds :func:`run_on_ptys` gives its child to finish before it is killed."""

_READS_PER_PROBE = 64
"""Read rounds per poll of the child: 64 KiB reads, so up to 4 MiB a probe, tens of MB/s."""


class PtysRun(NamedTuple):
    """How a :func:`run_on_ptys` child ended."""

    returncode: int
    output: str
    """What it wrote to the streams that were not ptys, in the order written."""


def run_on_ptys(
    argv: "list[str]",
    *,
    env: "dict[str, str]",
    output: Path,
    cwd: "Path | None" = None,
    stdout_pty: "tuple[int, int] | None" = None,
    stderr_pty: "tuple[int, int] | None" = None,
) -> PtysRun:
    """Run *argv* to its end, stdout and stderr each on a pty of the given size or not a terminal.

    A size is ``(columns, rows)``; ``(0, 0)`` leaves the pty as a fresh one
    reports itself. A stream given no pty goes to the file *output*, never to
    a pipe: the ptys are read while the child runs, so it never blocks on a
    full one, and a pipe read only after it exits would block a child that
    wrote more than it holds (64 KiB) for good (#1438). What reaches the ptys
    is read and dropped. A child still running at :data:`RUN_TIMEOUT` is
    killed, and the error carries its output; so is one left running when the
    wait is interrupted. The child leads a process group of its own, so the
    kill (:func:`~scripts.process_group.drain_after_kill`, bounded) reaches
    whatever it started too. Its ptys are never its controlling terminal.
    """
    masters: list[int] = []
    try:
        proc = _start(
            argv, env=env, cwd=cwd, output=output, masters=masters, sizes=(stdout_pty, stderr_pty)
        )
    except BaseException:
        for master in masters:
            os.close(master)
        raise

    def drained() -> None:
        """Read the ptys until none holds anything, so the child never blocks on a full one.

        At most :data:`_READS_PER_PROBE` rounds, so a child that never stops
        writing still lets :func:`wait_for` look at its deadline.
        """
        live = list(masters)
        for _ in range(_READS_PER_PROBE):
            if not live:
                return
            ready, _, _ = select.select(live, [], [], 0)
            if not ready:
                return
            live = [fd for fd in live if fd not in ready or _read_some(fd)]

    def exited() -> bool:
        drained()
        return proc.poll() is not None

    try:
        wait_for(
            exited,
            RUN_TIMEOUT,
            interval=0.05,
            on_timeout=lambda: f"{argv} still running after {RUN_TIMEOUT:g} s",
        )
    except WaitTimeoutError as e:
        raise AssertionError(f"{e}; its output:\n{output.read_text(errors='replace')}") from None
    finally:
        try:
            # Timed out or interrupted (Ctrl+C, pytest-timeout): nothing of it may outlive us.
            # Exited: what it left in its group goes the same way.
            drain_after_kill(proc)
        except UndrainedError as e:
            raise AssertionError(f"{argv}: {e}")  # noqa: B904 -- chained to what was in flight
        finally:
            for master in masters:
                os.close(master)
    return PtysRun(proc.returncode, output.read_text(errors="replace"))


def _read_some(fd: int) -> bool:
    """Read what pty master *fd* holds; False once it has no writer left (EOF, or EIO)."""
    try:
        return bool(os.read(fd, 65536))
    except OSError:  # EIO: every slave closed
        return False


def _start(
    argv: "list[str]",
    *,
    env: "dict[str, str]",
    cwd: "Path | None",
    output: Path,
    masters: "list[int]",
    sizes: "tuple[tuple[int, int] | None, tuple[int, int] | None]",
) -> "subprocess.Popen[bytes]":
    """Start *argv* for :func:`run_on_ptys`, appending each pty's master to *masters*.

    Every slave is closed here on every path, the child holding its own copies;
    the masters are the caller's to close, whether this returns or raises.
    """
    slaves: list[int] = []
    try:
        with output.open("wb") as sink:
            streams: dict = {"stdout": sink, "stderr": sink}
            for name, size in zip(("stdout", "stderr"), sizes, strict=True):
                if size is None:
                    continue
                master, slave = os.openpty()
                masters.append(master)
                slaves.append(slave)
                if size != (0, 0):
                    set_winsize(slave, *size)
                streams[name] = slave
            return subprocess.Popen(
                argv,
                env=env,
                cwd=cwd,
                stdin=subprocess.DEVNULL,
                start_new_session=True,
                **streams,
            )
    finally:
        for slave in slaves:
            os.close(slave)
