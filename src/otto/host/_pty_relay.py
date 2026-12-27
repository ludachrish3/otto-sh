"""Run a command on a new pseudo-terminal, relaying it to this process's pipes.

Usage: ``python -I _pty_relay.py GRACE TERM COMMAND [ARG...]``

A local shell session that should read a terminal runs its shell through this
relay: otto keeps talking to the relay over pipes, and the command gets a
pseudo-terminal as its controlling terminal, with ``TERM`` set to *TERM*, so
an application that prompts only on a terminal prompts. otto passes the
terminal type every session gives its programs (``SESSION_TERM`` in
``otto/host/terminal_mapping.py``; this module imports nothing of otto's).

- The relay's first output is :data:`PID_MARK`, the command's process id and
  a newline; what the terminal prints follows. The mark tells that line from
  anything the interpreter printed before it (a startup warning). What
  arrives on stdin is written to the terminal.
- The relay exits with the command's exit status (``128 + N`` for a command
  killed by signal ``N``).
- When stdin ends, the terminal's end-of-file character is typed, and typed
  again every quarter second until the shell exits: a shell that switches its
  terminal's mode, as readline does around every command, can drop an
  end-of-file typed while it switched.
- On ``TERM`` (or ``HUP``/``INT``), or once its stdout is gone, the relay
  stops the command's session: ``TERM`` to every process of it, then up to
  *GRACE* seconds for every process but the command itself to go (an
  interactive shell ignores ``TERM``). Then the command is asked to exit with
  the terminal still open: one ``HUP`` (and ``CONT``, for a stopped one), and
  the line-kill and end-of-file characters for a shell that ignores or
  handles ``HUP``. It
  has what is left of *GRACE* to exit, so a shell's ``EXIT`` handler runs to
  its end within that; what the terminal prints meanwhile is dropped. Only
  then is the terminal hung up, and what is left ``KILL``ed, sweep after
  sweep until none is found. The terminal stays open that long because
  closing it both ends the shell's input and signals it, in no fixed order,
  and a shell signalled inside its ``EXIT`` handler ends without finishing it. A
  process that shows as a zombie is signalled with the rest (Linux shows one
  whose main thread exited, while its other threads run on, as a zombie) but
  is neither waited for nor counted as found. The command
  leads that session, and every job it starts stays in it whatever process
  group job control gives the job, so nothing it started is left running
  unless it left the session (``setsid``). Further stop signals are ignored
  while it stops. A relay killed outright stops nothing; otto then sweeps the
  session itself with :func:`kill_session`, from the process id the relay
  printed.

*GRACE* is otto's stop grace, handed in by otto so it is decided in one place.
The module imports nothing but the standard library and is run by path, so it
costs nothing at otto's startup; otto imports it only for :data:`PID_MARK`,
:func:`kill_session` and :func:`parent_of`. There are no threads: one
``select`` loop, woken by signals through a wakeup pipe.
"""

import contextlib
import errno
import os
import pty
import select
import signal
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

# The terminal's end-of-file character (VEOF), typed when the relay's stdin ends.
_EOF_BYTE = b"\x04"
# How often the end-of-file character is typed again after stdin ended.
_EOF_REPEAT = 0.25
# What a stop types to a shell that did not end on ``HUP``: the line-kill
# character (VKILL) first, since end-of-file ends a shell only on an empty line
# and a line typed but not entered would otherwise keep it; nothing of that
# line is run.
_EXIT_KEYS = b"\x15" + _EOF_BYTE
_READ_SIZE = 65536
PID_MARK = "__OTTO_PTY_RELAY_PID__ "
"""What starts the relay's first line, before the command's process id."""
# KILL sweeps at most, each repeated while the one before found a process.
_KILL_SWEEPS = 10
_STOP_SIGNALS = (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)
# Reads one :func:`_discard` makes at most, so output that never stops cannot
# keep a stop's wait from looking at its deadline.
_DISCARD_READS = 16
# The longest poll step while the stop waits for the session to empty.
_POLL = 0.02
# The first sleep of a wait for a process to end; each later one doubles, up
# to ``_POLL`` (see :func:`_poll_step`).
_FIRST_POLL = 0.001
# How long one ``ps`` call may take (macOS, which has no /proc) before its
# answer counts as unreadable.
_PS_TIMEOUT = 5.0


class _Stop(Exception):  # noqa: N818 — a control-flow signal, not an error
    """Raised by a stop signal's handler, so a blocked write is left at once."""


def _exit_status(wait_status: int) -> int:
    """Return the shell's exit code; ``128 + N`` for a command ended by signal ``N``."""
    if os.WIFSIGNALED(wait_status):
        return 128 + os.WTERMSIG(wait_status)
    return os.WEXITSTATUS(wait_status)


def _write_all(fd: int, data: bytes) -> None:
    """Write all of *data* to *fd*, a blocking descriptor."""
    view = memoryview(data)
    while view:
        view = view[os.write(fd, view) :]


def _drain(master: int, out: int) -> None:
    """Copy what the terminal still holds to *out*, without waiting for more."""
    while True:
        ready, _, _ = select.select([master], [], [], 0)
        if not ready:
            return
        try:
            data = os.read(master, _READ_SIZE)
        except OSError:
            return
        if not data:
            return
        _write_all(out, data)


def _discard(master: int) -> None:
    """Read and drop what the terminal holds, so no writer to it blocks while the stop runs.

    At most ``_DISCARD_READS`` reads: the caller polls, and comes back for the rest.
    """
    with contextlib.suppress(OSError):
        for _ in range(_DISCARD_READS):
            if not (select.select([master], [], [], 0)[0] and os.read(master, _READ_SIZE)):
                return


def _poll_step(sleeps: int) -> float:
    """Return the sleep before the next look at a process the relay waits on, after *sleeps*.

    ``_FIRST_POLL``, doubling to ``_POLL``: an idle shell asked to exit ends
    within a few milliseconds, and a first sleep of ``_POLL`` made every stop
    wait that long for it. ``otto.utils.ramped_interval`` is otto's own
    schedule; the relay runs on the standard library alone, so it has this one.
    """
    return min(_POLL, _FIRST_POLL * 2**sleeps)


def _reap(pid: int, within: float, *, each_poll: "Callable[[], None] | None" = None) -> int | None:
    """Wait up to *within* seconds for *pid* to end; its wait status, or ``None``.

    *each_poll* runs before every look at the process, the first included.
    The looks are paced by :func:`_poll_step`.
    """
    deadline = time.monotonic() + within
    sleeps = 0
    while True:
        if each_poll is not None:
            each_poll()
        try:
            done, status = os.waitpid(pid, os.WNOHANG)
        except ChildProcessError:  # reaped already
            return None
        if done:
            return status
        # The relay runs by path on the standard library alone, so otto's
        # wait_for cannot be imported here.
        # ast-grep-ignore: no-handrolled-deadline-poll
        if time.monotonic() >= deadline:
            return None
        time.sleep(_poll_step(sleeps))
        sleeps += 1


_PROC = Path("/proc")


def _parse_ps(text: str) -> dict[int, bool]:
    """Read ``ps -o pid= -o stat=`` output: each process id, and whether it shows as a zombie."""
    return {
        int(words[0]): words[1].startswith("Z")
        for words in (line.split() for line in text.splitlines())
        if len(words) == 2 and words[0].isdigit()  # noqa: PLR2004 — pid and state
    }


def _all_pids() -> dict[int, bool | None]:
    """Every process id on this machine, and whether it shows as a zombie: ``/proc``, else ``ps``.

    ``/proc`` does not say the state in its listing (``None``); :func:`_zombie`
    reads it there.
    """
    if _PROC.is_dir():
        return {int(entry.name): None for entry in _PROC.iterdir() if entry.name.isdigit()}
    import subprocess  # macOS: no /proc

    # Bounded, as parent_of's is: a listing that does not come lists nothing.
    try:
        listed = subprocess.run(
            # One -o per column: POSIX ps reads all after the first "=" as one header.
            ["ps", "-A", "-o", "pid=", "-o", "stat="],  # noqa: S607 — ps from PATH, as any shell finds it
            capture_output=True,
            text=True,
            check=False,
            timeout=_PS_TIMEOUT,
        )
    except (OSError, subprocess.TimeoutExpired):
        return {}
    return dict(_parse_ps(listed.stdout))


def _zombie(pid: int) -> bool:
    """Whether *pid* shows as a zombie in ``/proc``; ``False`` where it cannot tell."""
    try:
        stat = (_PROC / str(pid) / "stat").read_text()
    except OSError:
        return False
    # The state follows the command name, which is in parentheses and may hold any.
    return stat[stat.rfind(")") + 2 : stat.rfind(")") + 3] == "Z"


def parent_of(pid: int) -> int | None:
    """Return *pid*'s parent process id (``/proc``, else ``ps``); ``None`` if it cannot be read."""
    if _PROC.is_dir():
        try:
            stat = (_PROC / str(pid) / "stat").read_text()
        except OSError:
            return None
        fields = stat[stat.rfind(")") + 2 :].split()
        return int(fields[1]) if len(fields) > 1 and fields[1].isdigit() else None
    import subprocess  # macOS: no /proc

    # Bounded: the caller is otto's own teardown, which must not wait on a
    # stalled ``ps``. An answer that does not come in time is "cannot be read".
    try:
        listed = subprocess.run(  # noqa: S603 — a fixed argv but for a pid
            ["ps", "-o", "ppid=", "-p", str(pid)],  # noqa: S607 — ps from PATH, as any shell finds it
            capture_output=True,
            text=True,
            check=False,
            timeout=_PS_TIMEOUT,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    words = listed.stdout.split()
    return int(words[0]) if len(words) == 1 and words[0].isdigit() else None


def _members(sid: int) -> list[tuple[int, bool]]:
    """Every process of session *sid* but this one, and whether it shows as a zombie.

    Zombies are listed and signalled too: Linux shows a process whose main
    thread has exited as a zombie while its other threads run on. They are
    left out only of what the stop counts as still there (:func:`_live`): a
    true zombie stays listed until its parent reaps it, and a parent that left
    the session never may, so counted it would hold the stop's grace for its
    whole length and make every ``KILL`` sweep find something.
    """
    me, found = os.getpid(), []
    for pid, zombie in _all_pids().items():
        if pid == me:
            continue
        with contextlib.suppress(OSError):
            if os.getsid(pid) == sid:
                found.append((pid, _zombie(pid) if zombie is None else zombie))
    return found


def _live(members: list[tuple[int, bool]]) -> list[int]:
    """Return the process ids of *members* that do not show as zombies."""
    return [pid for pid, zombie in members if not zombie]


def _signal_session(sid: int, sig: int) -> bool:
    """Send *sig* to every process of session *sid*, zombies too; whether a non-zombie was there.

    A process is signalled a moment after it was listed, so one that ended
    and whose id went to a new process in that moment would be signalled in
    its place; that needs the machine's whole pid range to wrap within it,
    and is accepted.
    """
    found = False
    for pid, zombie in _members(sid):
        with contextlib.suppress(OSError):
            os.kill(pid, sig)
            found = found or not zombie
    return found


def kill_session(sid: int) -> None:
    """``KILL`` every process of session *sid*, sweep after sweep until one finds none.

    One sweep is a snapshot: a process forked while it runs is caught by the
    next. Zombies are signalled but not counted (:func:`_members`), and at most
    ``_KILL_SWEEPS`` sweeps are made, so nothing can hold it. The relay's own stop and
    otto, which sweeps the session of a relay it killed outright, both call
    it.
    """
    for _ in range(_KILL_SWEEPS):
        if not _signal_session(sid, signal.SIGKILL):
            return


def _ignore_stops() -> None:
    for sig in _STOP_SIGNALS:
        signal.signal(sig, signal.SIG_IGN)


def _ask_to_exit(pid: int, master: int) -> "Callable[[], None]":
    """Ask the command to exit, its terminal still open; return what each poll of the wait does.

    One ``HUP``, on which a shell runs its ``EXIT`` handler and ends, then
    ``CONT`` so a stopped one sees it. Exactly one: a second ``HUP`` inside
    the handler ends the shell at once, which is why the terminal is not
    closed yet. A shell that ignores ``HUP``, or handles it and stays, exits
    on the end of its input instead, so ``_EXIT_KEYS`` are typed too, and
    typed again as the end-of-file character is when stdin ends (see the
    module docstring). A shell that does neither (``ignoreeof`` on top of an
    ignored ``HUP``) is hung up and killed when the grace is over.
    Each poll also drops what the terminal printed, so a handler that prints
    is never blocked.
    """
    with contextlib.suppress(OSError):
        os.kill(pid, signal.SIGHUP)
        os.kill(pid, signal.SIGCONT)
    typed_at: list[float] = []

    def poll() -> None:
        _discard(master)
        now = time.monotonic()
        if not typed_at or now - typed_at[0] >= _EOF_REPEAT:
            typed_at[:] = [now]
            with contextlib.suppress(OSError):
                os.write(master, _EXIT_KEYS)

    return poll


def _stop(pid: int, master: int, grace: float) -> int:
    """Stop the command's whole session; the exit code.

    ``TERM``, the grace, the ask to exit (:func:`_ask_to_exit`), and only once
    the command has gone or the grace is over the hang-up and ``KILL``. The
    grace is one budget: what the session's other processes leave of it after
    ``TERM`` is the shell's after the ask, so its ``EXIT`` handler runs; an
    idle shell ends on the ask at once.
    """
    _ignore_stops()
    deadline = time.monotonic() + grace
    _signal_session(pid, signal.SIGTERM)
    # A program's TERM trap runs now; an interactive shell ignores TERM and
    # waits for the hangup. The grace ends once only the shell is left, so an
    # idle shell costs no wait.
    sleeps = 0
    while time.monotonic() < deadline and any(p != pid for p in _live(_members(pid))):
        _discard(master)
        time.sleep(_poll_step(sleeps))
        sleeps += 1
    status = _reap(pid, max(deadline - time.monotonic(), 0.0), each_poll=_ask_to_exit(pid, master))
    with contextlib.suppress(OSError):
        os.close(master)  # the hangup, for what is left: HUP to the foreground job
    kill_session(pid)
    if status is None:
        status = _reap(pid, grace)
    return 128 + signal.SIGTERM if status is None else _exit_status(status)


def _relay(pid: int, master: int, grace: float) -> int:
    def on_stop(_signum: int, _frame: object) -> None:
        _ignore_stops()
        raise _Stop

    for sig in _STOP_SIGNALS:
        signal.signal(sig, on_stop)
    try:
        return _loop(pid, master)
    except (_Stop, BrokenPipeError):
        # Asked to stop, or nobody reads the output any more.
        return _stop(pid, master, grace)


def _loop(pid: int, master: int) -> int:
    stdin, stdout = sys.stdin.fileno(), sys.stdout.fileno()
    wake_r, wake_w = os.pipe()
    os.set_blocking(wake_w, False)
    os.set_blocking(master, False)
    signal.set_wakeup_fd(wake_w)
    # A handler (not the default "ignore") so the wakeup pipe sees the child's end.
    signal.signal(signal.SIGCHLD, lambda _s, _f: None)
    _write_all(stdout, f"{PID_MARK}{pid}\n".encode())

    pending = b""
    reading_stdin = True
    terminal_open = True
    while True:
        done, status = os.waitpid(pid, os.WNOHANG)
        if done:
            if terminal_open:
                _drain(master, stdout)
            return _exit_status(status)
        readers = [wake_r]
        if terminal_open:
            readers.append(master)
            if reading_stdin and not pending:
                readers.append(stdin)
        writers = [master] if pending and terminal_open else []
        timeout = _EOF_REPEAT if terminal_open and not reading_stdin else None
        try:
            readable, writable, _ = select.select(readers, writers, [], timeout)
        except InterruptedError:
            continue
        if not (readable or writable):  # stdin has ended and the shell runs on
            pending += _EOF_BYTE
            continue
        if wake_r in readable:
            with contextlib.suppress(BlockingIOError):
                os.read(wake_r, 512)
        if master in readable:
            try:
                data = os.read(master, _READ_SIZE)
            except BlockingIOError:
                data = None
            except OSError as exc:
                # EIO: every holder of the terminal's other end has closed it.
                if exc.errno != errno.EIO:
                    raise
                data = b""
            if data:
                _write_all(stdout, data)
            elif data == b"":
                # The terminal has ended, but the shell may run on: keep
                # waiting for its exit (SIGCHLD wakes the loop) or a stop.
                terminal_open = False
                pending = b""
        if stdin in readable:
            data = os.read(stdin, _READ_SIZE)
            if data:
                pending += data
            else:
                reading_stdin = False
                pending += _EOF_BYTE
        if master in writable and pending:
            with contextlib.suppress(BlockingIOError):
                pending = pending[os.write(master, pending) :]


def main(argv: list[str]) -> int:
    if len(argv) < 3:  # noqa: PLR2004 — GRACE, TERM and a command
        sys.stderr.write("usage: _pty_relay.py GRACE TERM COMMAND [ARG...]\n")
        return 2
    grace, term, argv = float(argv[0]), argv[1], argv[2:]
    pid, master = pty.fork()
    if pid == 0:  # the child: the terminal is its stdin, stdout, stderr and controlling terminal
        os.environ["TERM"] = term
        try:
            os.execvp(argv[0], argv)  # noqa: S606 — the relay's job: run the command it was given
        except OSError as exc:
            sys.stderr.write(f"{argv[0]}: {exc.strerror}\n")
        os._exit(127)
    return _relay(pid, master, grace)


if __name__ == "__main__":
    # os._exit: nothing is buffered (every write is os.write), and a stdout
    # that is gone must not turn the exit status into a flush error's 120.
    os._exit(main(sys.argv[1:]))
