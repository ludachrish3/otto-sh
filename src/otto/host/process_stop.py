"""One stop for a local shell session's process group, and the marked stop for a remote shell.

A local shell session (:class:`~otto.host.session.LocalSession`) leads its
own process group, and closing it stops that group (:func:`stop_local_session_group`):
``TERM`` first, which the shell or a member can ignore, so the stop is
bounded by ``_EXEC_REAP_TIMEOUT`` (the grace). A shell that OUTLIVES the
signal by the grace is killed, and so is whatever is left in the group once
the grace is over (a member that ignores the signal, a ``nohup`` child). A
group that is empty when the shell exits ends the stop at once. A process
that left the group (``setsid``) is never reached. :class:`LocalStoppable`
signals the group, and never once the leader is known to be reaped (asyncio
has set its ``returncode``); see :class:`LocalStoppable` for the window
before that.

A local named session with a terminal (the default of ``open_session``) has one more layer: the
process otto starts and whose group is stopped is the terminal's relay
(``_pty_relay.py``), and the shell is the relay's child, leading a session of
its own on the terminal. Its jobs get process groups of their own (job
control), but stay in its session. The relay passes the stop on: on ``TERM``
it sends ``TERM`` to every process of the shell's session and gives them the
same grace (``_EXEC_REAP_TIMEOUT``, handed to the relay) to go. What is left
of the grace is the shell's: it is asked to exit with its terminal still
open, so its ``EXIT`` handler runs to its end within that. Then the relay
hangs the terminal up and ``KILL``s what is left (:func:`relay_stop_wait` is
how long otto waits for it). Where otto has to ``KILL`` the relay itself, it
sweeps the shell's session with the relay's own
:func:`~otto.host._pty_relay.kill_session`, so nothing the shell started is
left either way. A process that left the shell's session (``setsid``) is
never reached.

Callers reach :func:`stop_process` through this module (``process_stop.
stop_process``), never a name imported into their own namespace, so one seam
replaces it.

A REMOTE shell otto cannot signal as a group (no terminal to hang up, a server
that signals one process, a ``docker exec`` whose client went away) is stopped
by MARK instead: it is started with a token in its environment
(:func:`marked_shell_command`, or the caller's own ``-e``), every process it
starts inherits the token, and :func:`reap_marked_command` stops each process
that carries it: ``TERM`` and the local stop's grace, then ``KILL`` for what
outlives it.
"""

import asyncio
import contextlib
import logging
import math
import os
import shlex
import signal
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol, cast

from typing_extensions import override

from .command_frame import SESSION_SHELL
from .host import _EXEC_REAP_TIMEOUT, EXEC_CANCEL_REAP_BOUND

logger = logging.getLogger(__name__)

SESSION_MARK = "OTTO_SESSION"
"""The environment variable a shell session without a terminal is started with.

Its value is the session's token; every process the shell starts inherits
it, and that is how a command otto gives up on is found and stopped
(:func:`reap_marked_command`). The stop ends the session, so it reaches
everything the session started and is still running, a background job from
an earlier command included. A command can read the variable; a process
started without it is not stopped, which is how a daemon otto launches
(:func:`otto.host.daemon.launch_command`) outlives the stop."""


def relay_grace() -> float:
    """Return the stop grace a terminal relay is handed: the local stop's, ``_EXEC_REAP_TIMEOUT``.

    Read when a relay starts, so the grace has one knob in this module.
    """
    return _EXEC_REAP_TIMEOUT


def relay_stop_wait() -> float:
    """Return the seconds otto waits for a terminal relay to end after ``TERM``, then kills it.

    The relay's own grace (:func:`relay_grace`) and a second more for its
    hang-up and ``KILL`` sweeps, so otto's wait never cuts the relay's stop
    short.
    """
    return relay_grace() + 1.0


MARKED_TERM_GRACE = math.ceil(_EXEC_REAP_TIMEOUT)
"""Whole seconds the marked stop waits after ``TERM`` before it kills what is left.

The local stop's grace (``_EXEC_REAP_TIMEOUT``), rounded up to whole seconds
because BusyBox ``sleep`` takes no fraction."""


def reap_marked_script(variable: str) -> str:
    """Return the ``sh`` script that stops every process started with ``variable=$1`` set.

    It reads ``/proc/<pid>/environ``, which holds the environment a process
    was STARTED with: the marked shell itself, each subshell it forks and
    each command it runs, however deep, and whatever outlived its parent.

    Every marked process is frozen (``STOP``, two sweeps), then sent
    ``TERM`` while frozen and let go (``CONT``), so each meets ``TERM``
    before it runs anything more: a command can flush and run its trap, as
    under the local stop (:func:`stop_process`). A sweep visits ``/proc`` in
    name order, so it can reach a command before the shell that waits for
    it; signalled while the shell ran, the command could end and release
    that shell to run its next statement before the sweep reached it. A
    frozen shell runs nothing, and a shell that does not trap ``TERM`` ends
    on it before it runs on. A shell whose own ``TERM`` trap returns runs
    on, as its author wrote it.

    The grace is then :data:`MARKED_TERM_GRACE` seconds at most, one probe
    (signal ``0``) each second, and it ends at the first probe that finds no
    marked process: one probe when everything has ended on ``TERM`` by the
    first look, plus one second for each further look, and nothing more is
    swept, since nothing is left to start a marked process. What is left
    when the grace is over (a process that ignores ``TERM``; one that a trap
    or a respawning loop forked meanwhile, which inherits the token) is
    frozen again (two ``STOP`` sweeps) before any is killed, and the
    ``KILL`` sweep is repeated until one finds nothing (ten at most), so a
    process started mid-sweep is caught by the next. The script's own
    processes do not carry the token and are never matched: the token is an
    argument of the
    sweeping shell and of its ``grep``, never in their environment.

    A sweep is ONE ``grep`` over every ``/proc/<pid>/environ``, whatever the
    number of processes, and then one ``kill`` (a shell builtin) for each
    file it lists. A ``grep`` for each process costs one new process each,
    which on a slow host is most of the time a stop has: 100 processes took
    7 seconds a sweep on an emulated guest, and one ``grep`` takes half a
    second there. What is killed is decided from the names ``grep`` lists,
    never from its exit status, which is an error whenever a file could not
    be read or its process had gone. The token is matched as a pattern, not
    with ``-F``: BusyBox ``grep -F`` reads an ``environ`` file only as far as
    its first NUL byte, so it finds the mark in a process's first variable
    alone. A token is hexadecimal digits, which mean themselves in a pattern.

    Only what BusyBox ``sh`` and ``grep`` have. Where a sweep cannot list
    anything it matches nothing and ends: a host with no ``/proc``, no
    ``grep``, or so many processes that their paths exceed what one command
    may be given as arguments (about 25 bytes a process against a limit of
    at least 128 KiB). A process is signalled up to one sweep after its file
    was read, so a pid that ended and was handed to a new process within
    that sweep would be signalled in its place; that needs the host's whole
    pid range to be used up within one sweep.

    It reaches what the user running it may read: another user's process
    (after ``su`` or ``sudo``) and a process that rewrote its environment
    area are not matched. Two narrow gaps are accepted: a bash
    that turned job control on (``set -m``) is handed control when its
    command is frozen, and may run on if the sweep reaches the command
    first; and a process forked by one that was itself forked during the
    last two ``STOP`` sweeps is killed without having been frozen.
    """
    return (
        "t=$1; s() { f=; for e in $(cd /proc 2>/dev/null && "
        f'grep -l "{variable}=$t" [0-9]*/environ 2>/dev/null); do '
        'kill "$1" "${e%/environ}" 2>/dev/null && f=1; done; }; '
        "s -STOP; s -STOP; s -TERM; s -CONT; "
        f'n=0; while [ -n "$f" ] && [ $n -lt {MARKED_TERM_GRACE} ]; do '
        's -0; [ -n "$f" ] || break; sleep 1; n=$((n + 1)); done; '
        '[ -z "$f" ] || { s -STOP; s -STOP; '
        'n=0; while [ $n -lt 10 ]; do s -KILL; [ -n "$f" ] || break; n=$((n + 1)); done; }; :'
    )


def reap_marked_command(variable: str, token: str) -> str:
    """Return the command that runs :func:`reap_marked_script` for *token*."""
    return f"sh -c {shlex.quote(reap_marked_script(variable))} sh {token}"


def marked_shell_command(variable: str, token: str) -> str:
    """Return the command that starts the user's login shell with ``variable=token`` set.

    For a channel opened with a command, which the server hands to the
    user's shell: that shell replaces itself with a login shell (``-l``, so
    the profile is read as a plain shell channel reads it) that reads its
    commands from the channel. The token is in the new shell's own start
    environment, where :func:`reap_marked_script` finds it.

    The login shell's stderr is joined to its stdout. A server started
    without a pty gives the command two pipes and forwards them in the order
    it finds them, not the order they were written, so output from the two
    could arrive out of order and stderr could arrive after the command's
    end marker. One pipe keeps the order written.
    """
    return f"{variable}={token} exec {SESSION_SHELL} -l 2>&1"


class StoppableProcess(Protocol):
    """A started command, as :func:`stop_process` stops it.

    It may carry ``leader_grace``, the seconds the stop waits for the command
    to exit after ``TERM`` (:func:`_leader_grace`); one without it is given
    ``_EXEC_REAP_TIMEOUT``.
    """

    def send(self, sig: "Literal['TERM', 'KILL']") -> None:
        """Deliver *sig*; raise :class:`ProcessLookupError` when the command is gone.

        Any other failure to deliver is an :class:`OSError`.
        """
        ...

    async def wait(self) -> None:
        """Return once the command has exited; a failure to tell is an :class:`OSError`."""
        ...

    def group_gone(self) -> bool:
        """Whether nothing is left of the command's process group, as far as otto can see.

        ``True`` where the group cannot be seen, so the stop never waits for it there.
        """
        ...

    def kill_group(self) -> None:
        """``KILL`` what is left of the command's process group; an empty group is no error."""
        ...


async def _exited_within(proc: StoppableProcess, bound: float) -> bool:
    """Whether *proc* exits within *bound* seconds."""
    try:
        await asyncio.wait_for(proc.wait(), timeout=bound)
    except asyncio.TimeoutError:
        return False
    return True


def _leader_grace(proc: StoppableProcess) -> float:
    """Seconds *proc* is given to exit after ``TERM``: its ``leader_grace``, else the stop grace."""
    return getattr(proc, "leader_grace", _EXEC_REAP_TIMEOUT)


async def stop_process(proc: StoppableProcess) -> None:
    """Stop *proc*: ``TERM``, then ``KILL`` what outlives it by its ``leader_grace``.

    The command itself is killed if it has not exited by the end of the
    grace. If it has, what is left of its process group is given the rest
    of the grace to go, then killed; a group that is already empty ends the
    stop with no wait. A :class:`ProcessLookupError` from any signal means
    the command is gone and ends the escalation. Every wait is bounded, so a
    command that never reports its exit cannot hold the stop open.
    """
    loop = asyncio.get_running_loop()
    grace = _leader_grace(proc)
    grace_ends = loop.time() + grace
    try:
        proc.send("TERM")
    except ProcessLookupError:
        return
    if await _exited_within(proc, grace):
        await _kill_group_left_after(proc, grace_ends - loop.time())
        return
    try:
        proc.send("KILL")
    except ProcessLookupError:
        return
    await _exited_within(proc, _EXEC_REAP_TIMEOUT)


async def _kill_group_left_after(proc: StoppableProcess, bound: float) -> None:
    """Give what is left of *proc*'s group *bound* seconds to go, then ``KILL`` it.

    The first probe is immediate, so an empty group costs no wait.
    """
    from ..utils import WaitTimeoutError, wait_for_async

    try:
        await wait_for_async(
            proc.group_gone,
            max(bound, 0.0),
            interval=_GROUP_POLL_INTERVAL,
            on_timeout="process group outlived the grace",
        )
    except WaitTimeoutError:
        proc.kill_group()


_GROUP_POLL_INTERVAL = 0.05
"""Seconds between looks at whether a stopped command's process group has emptied."""


async def _stop_quietly(proc: StoppableProcess) -> None:
    """:func:`stop_process`, with a failing stop logged, never raised.

    The stop's own failure (``EPERM`` from ``killpg``) must not replace what
    the caller is doing: a stop that could not be delivered changes nothing
    the caller can act on.
    """
    try:
        await stop_process(proc)
    except OSError as exc:
        logger.debug("stop of TERM command failed: %s", exc)


async def stop_local_session_group(proc: StoppableProcess, *, what: str) -> None:
    """Stop a local session's process group *proc*: ``TERM`` first, bounded, never torn.

    Run under :func:`~otto.lifecycle.compensate`, so a cancellation landing
    while the process is stopped is held until the stop finishes, and the
    stop is bounded by :data:`~otto.host.host.EXEC_CANCEL_REAP_BOUND`. A
    failing stop is logged, never raised.
    """
    from ..lifecycle import compensate

    await compensate(
        _stop_quietly(proc),
        timeout=EXEC_CANCEL_REAP_BOUND,
        what=what,
    )


_LOCAL_SIGNALS = {
    "TERM": signal.SIGTERM,
    "KILL": signal.SIGKILL,
}


class LeaderExitProtocol(asyncio.subprocess.SubprocessStreamProtocol):
    """A local shell session's subprocess protocol: also says when the LEADER has exited.

    :meth:`asyncio.subprocess.Process.wait` cannot say that on every Python
    otto supports: from 3.11.x on it returns only once every pipe has closed
    as well, so a group member that survives the leader and holds its output
    (a child ignoring ``HUP``) keeps it pending. asyncio calls
    :meth:`process_exited` when the leader is reaped, before and apart from
    pipe closure, on 3.10 through 3.14 alike; :attr:`leader_exited` is set
    there.

    It also says when this process has closed every pipe to the command
    (:attr:`pipes_closed`). Closing the transport does not close them at
    once: asyncio closes each pipe's fd on a later turn of the loop, and only
    then tells the protocol (:meth:`pipe_connection_lost`). Until then a
    process that kept the command's output can still write to it.
    """

    def __init__(self, limit: int, loop: asyncio.AbstractEventLoop) -> None:
        super().__init__(limit=limit, loop=loop)
        self.leader_exited = asyncio.Event()
        self.pipes_closed = asyncio.Event()
        self._open_pipes: set[int] = set()

    @override
    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        """Note which of the command's fds are pipes: :attr:`pipes_closed` waits for each."""
        super().connection_made(transport)
        pipes = cast("asyncio.SubprocessTransport", transport)
        self._open_pipes = {fd for fd in (0, 1, 2) if pipes.get_pipe_transport(fd) is not None}
        if not self._open_pipes:
            self.pipes_closed.set()

    @override
    def pipe_connection_lost(self, fd: int, exc: Exception | None) -> None:
        """Record that the pipe on *fd* is closed here; the last one sets :attr:`pipes_closed`.

        asyncio calls this a turn after it closed the pipe's fd, on 3.10
        through 3.15 alike, so a waiter woken by the event finds it closed.
        """
        try:
            super().pipe_connection_lost(fd, exc)
        finally:
            # Recorded whatever the stock protocol does, so close never waits on a lost pipe.
            self._open_pipes.discard(fd)
            if not self._open_pipes:
                self.pipes_closed.set()

    @override
    def process_exited(self) -> None:
        """Record the leader's exit, then let asyncio retire the transport as usual."""
        self.leader_exited.set()
        super().process_exited()


@dataclass(frozen=True)
class LocalGroup:
    """A local command started as the leader of its own session and process group."""

    transport: asyncio.SubprocessTransport
    """The command's transport; closing it releases the pipes."""
    process: asyncio.subprocess.Process
    """The command, with its piped streams."""
    leader_exited: asyncio.Event
    """Set once the leader itself is reaped, whoever still holds its output."""
    pipes_closed: asyncio.Event
    """Set once this process has closed every pipe to the command."""


async def spawn_local_group(
    argv: Sequence[str],
    *,
    stdin: int,
    stdout: int,
    stderr: int,
    cwd: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> LocalGroup:
    """Start *argv* locally as the leader of a new session and process group.

    Spawned through the loop API, so the caller holds the transport and can
    close it, and with :class:`LeaderExitProtocol`, so a stop waits on the
    leader alone. *stdin*, *stdout* and *stderr* take the
    ``asyncio.subprocess`` constants.
    """
    loop = asyncio.get_running_loop()

    def protocol_factory() -> LeaderExitProtocol:
        return LeaderExitProtocol(limit=2**16, loop=loop)

    transport, protocol = await loop.subprocess_exec(
        protocol_factory,
        *argv,
        stdin=stdin,
        stdout=stdout,
        stderr=stderr,
        cwd=cwd,
        env=env,
        start_new_session=True,
    )
    return LocalGroup(
        transport,
        asyncio.subprocess.Process(transport, protocol, loop),
        protocol.leader_exited,
        protocol.pipes_closed,
    )


class LocalStoppable:
    """A local shell's process: signals go to its process group until the leader is known reaped.

    The shell was started with ``start_new_session=True``, so its group id
    is the leader's pid; no lookup, which could race a fast exit.

    "Known reaped" is asyncio's ``returncode``, which lags the reap itself: on
    Python 3.10 and 3.11 the threaded child watcher can reap the leader before
    the loop sets ``returncode``. A ``killpg`` in that window signals whatever
    group members survive the leader, or fails with ``ESRCH``
    (:class:`ProcessLookupError`, which ends the stop) when none do. While a
    member survives, the pid is a live process group's id and is not handed
    to a new process; with none left the window is the few loop turns before
    ``returncode`` is set.

    The wait is on the leader alone (*leader_exited*, from
    :class:`LeaderExitProtocol`), never on the pipes: a member that outlives
    the leader is left as it is, and so is the output it holds.
    """

    def __init__(
        self,
        proc: "asyncio.subprocess.Process",
        leader_exited: asyncio.Event,
        *,
        relayed_session: int | None = None,
    ) -> None:
        """*relayed_session*: the session id of a relayed shell, swept on every ``KILL``."""
        self._proc = proc
        self._leader_exited = leader_exited
        self._relayed_session = relayed_session
        # A relay is given its own stop's length; a shell, the grace.
        self.leader_grace = _EXEC_REAP_TIMEOUT if relayed_session is None else relay_stop_wait()

    def _sweep_relayed_session(self) -> None:
        if self._relayed_session is not None:
            from . import _pty_relay  # stdlib only; loaded on a KILL leg alone

            _pty_relay.kill_session(self._relayed_session)

    def send(self, sig: "Literal['TERM', 'KILL']") -> None:
        """Signal the group; raise ProcessLookupError once the leader is known reaped or none is."""
        try:
            if self._proc.returncode is not None:
                raise ProcessLookupError(self._proc.pid)
            os.killpg(self._proc.pid, _LOCAL_SIGNALS[sig])
        finally:
            # A KILL reaches a relayed shell's session even when the relay
            # itself is gone (killed with the transport): it stopped nothing.
            if sig == "KILL":
                self._sweep_relayed_session()

    async def wait(self) -> None:
        """Return once the leader has exited, whoever still holds its output."""
        await self._leader_exited.wait()

    def group_gone(self) -> bool:
        """Whether the group has no member left (``killpg`` of signal 0 finds none).

        While a member survives, the group id is not handed to a new process,
        so the probe and :meth:`kill_group` reach this command's group only.
        Where only another user's processes remain (a local ``sudo`` command)
        the probe raises :class:`PermissionError`, which the quiet stop logs,
        and that group is not killed.
        """
        try:
            os.killpg(self._proc.pid, 0)
        except ProcessLookupError:
            return True
        return False

    def kill_group(self) -> None:
        """``KILL`` every member left in the group, and a relayed shell's session."""
        with contextlib.suppress(ProcessLookupError):
            os.killpg(self._proc.pid, signal.SIGKILL)
        self._sweep_relayed_session()
