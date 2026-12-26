"""The process group of a child started with ``start_new_session=True`` (Linux).

Such a child leads a group of its own (pgid == pid), and everything it starts
stays in that group unless it leaves on purpose. Signalling the group reaches
the grandchildren a signal to the child alone would miss: an xdist worker, a
make recipe's commands, otto's own children. Stdlib at import (the gate
scripts and the test suite share it); the post-kill drain borrows
``otto.utils.wait_for`` lazily, the repo's one poll-until-deadline.
"""

import contextlib
import math
import os
import signal
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# Fields of /proc/<pid>/stat after the `pid (comm) ` prefix: state is 0, ppid is
# 1, pgrp is 2, session is 3, starttime (clock ticks since boot, the kernel's own stamp of the
# process, so a reused pid is told apart) is 19.
_STATE = 0
_PPID = 1
_PGRP = 2
_SESSION = 3
_STARTTIME = 19


def proc_stat(pid: int) -> list[str] | None:
    """Return the fields of ``/proc/<pid>/stat`` after its ``pid (comm)``; None once *pid* is gone.

    ``comm`` may hold spaces and parentheses, so the split is after the LAST
    ``)``. A process reaped between the open and the read raises ESRCH, which
    is gone too, and so is a line cut short before the fields read here.
    """
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except (FileNotFoundError, ProcessLookupError):
        return None
    fields = stat[stat.rfind(")") + 2 :].split()
    return fields if len(fields) > _STARTTIME else None


def process_state(pid: int) -> str | None:
    """Return *pid*'s one-letter state (``S`` sleeping, ``Z`` zombie, ...); None once it is gone."""
    fields = proc_stat(pid)
    return None if fields is None else fields[_STATE]


def process_start(pid: int) -> int | None:
    """Return *pid*'s kernel start time (ticks since boot); None once it is gone.

    With the pid it names a process uniquely for the life of the machine:
    a record that holds both tells a reused pid from the one it recorded.
    """
    fields = proc_stat(pid)
    return None if fields is None else int(fields[_STARTTIME])


def alive(pid: int, started: int) -> bool:
    """Whether *pid* is still the very process that began at *started*, and running.

    The one reading of "the same process, still alive" the gate scripts share: the
    start time tells a reused pid from the process a record named, and a zombie
    has run its course. A pid that is gone answers False.
    """
    return process_start(pid) == started and process_state(pid) != "Z"


def ancestors(pid: int) -> list[int]:
    """Return *pid*'s parent, grandparent, ... up to (not including) pid 0.

    Read from ``/proc`` at call time: a process reparented by its parent's
    death answers with its new parent. *pid* itself is not in the list; a
    *pid* that is gone answers ``[]``.
    """
    chain: list[int] = []
    current = pid
    while True:
        fields = proc_stat(current)
        if fields is None:
            return chain
        parent = int(fields[_PPID])
        if parent <= 0 or parent in chain:
            return chain
        chain.append(parent)
        current = parent


def _members(field: int, value: int) -> list[int]:
    """Return the pids whose stat *field* is *value* now; empty where ``/proc`` is absent."""
    proc = Path("/proc")
    if not proc.is_dir():
        return []
    members = []
    for entry in proc.iterdir():
        if entry.name.isdigit():
            try:
                fields = proc_stat(int(entry.name))
            except OSError:
                continue
            if fields is not None and fields[field] == str(value):
                members.append(int(entry.name))
    return members


def group_members(pgid: int) -> list[int]:
    """Return the pids now in group *pgid*; empty where ``/proc`` is absent."""
    return _members(_PGRP, pgid)


def session_members(sid: int) -> list[int]:
    """Return the pids now in session *sid*, every group in it; empty where ``/proc`` is absent.

    A job-control shell started with ``start_new_session=True`` leads a
    session (sid == pid) and runs each job in a group of its own inside it,
    so the session is what holds everything the shell started.
    """
    return _members(_SESSION, sid)


def group_alive(pgid: int) -> bool:
    """Whether any process is left in group *pgid*.

    A zombie not yet reaped is still a member, and so is one that is not ours
    to signal (a lane that escalated through sudo): that is alive, not gone.
    """
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def signal_group(pgid: int, sig: signal.Signals = signal.SIGKILL) -> None:
    """Send *sig* to group *pgid*; a group already gone is no error.

    Reaping the child that leads it is the caller's.
    """
    with contextlib.suppress(ProcessLookupError):
        os.killpg(pgid, sig)


# --- running a lane and outliving nothing of it -------------------------------

POST_KILL_DRAIN_S = 30.0
"""How long a group is waited for after SIGKILL before it is called undrained.

After SIGKILL only a zombie under a non-reaping init or a process the user
cannot signal survives, and waiting longer does not change that.
"""
_LINGER_REPORT_INTERVAL_S = 10.0


class UndrainedError(RuntimeError):
    """A SIGKILLed group that still had members at the post-kill budget."""

    def __init__(self, pgid: int, pids: list[int]) -> None:
        self.pgid = pgid
        self.pids = pids
        super().__init__(
            f"process group {pgid} still has members after SIGKILL and {POST_KILL_DRAIN_S:g}s: "
            f"pids {' '.join(map(str, pids)) or 'unknown'}"
        )


@dataclass(frozen=True)
class RunResult:
    """What a run saw: the direct child's exit status and its captured output ("" uncaptured)."""

    status: int
    output: str


def kill_group(pgid: int) -> None:
    """SIGKILL the group *pgid*.

    A member we may not signal (a lane that escalated through sudo) is the
    undrained verdict, raised as :class:`UndrainedError`.
    """
    try:
        signal_group(pgid, signal.SIGKILL)
    except PermissionError:
        raise UndrainedError(pgid, group_members(pgid)) from None


def drain_after_kill(proc: "subprocess.Popen[Any]") -> None:
    """SIGKILL *proc*'s group and wait :data:`POST_KILL_DRAIN_S` for it to empty.

    One deadline covers reaping the direct child (killed, it is a zombie until
    it is reaped, and a zombie is still a member of its group) and the group
    draining. Everything that stops this from confirming an empty group is the
    undrained verdict, never another exception: a member we may not signal, the
    group not empty at the budget, or more interrupts while waiting (they are
    ignored until the deadline). Raises :class:`UndrainedError` naming the
    members still there. The child is reaped by ``poll``, never ``wait``: an
    interrupt inside ``wait`` can leave its lock held (#1955).
    """
    from otto.utils import WaitTimeoutError, wait_for  # the one poll-until-deadline spelling

    pgid = proc.pid
    deadline = time.monotonic() + POST_KILL_DRAIN_S
    kill_group(pgid)
    while True:
        try:
            wait_for(
                lambda: proc.poll() is not None and not group_alive(pgid),
                max(0.0, deadline - time.monotonic()),
                on_timeout="group not empty",
            )
        except WaitTimeoutError:
            raise UndrainedError(pgid, group_members(pgid)) from None
        except KeyboardInterrupt:
            if time.monotonic() < deadline:
                continue
            raise UndrainedError(pgid, group_members(pgid)) from None
        return


STOP_SIGNALS = frozenset({signal.SIGINT, signal.SIGTERM})
"""The signals that interrupt a lane run: Ctrl+C, and the SIGTERM the gates treat the same way."""

_POLL_S = 0.05
_DRAIN_PASS_S = _POLL_S
"""How long one poll may read a captured lane's pipe before it looks at its interrupts again.

A lane that writes faster than the runner reads keeps the pipe readable for as long
as it writes; a drain that ran until the pipe was empty would hold the interrupt and
kill-deadline checks back for that long. One poll interval keeps an interrupt's
latency at two intervals while a flooding lane still gets half the reader's speed.
"""


def run_awaiting_descendants(
    args: "list[str] | str",
    *,
    cwd: Path,
    env: "dict[str, str] | None" = None,
    shell: bool = False,
    capture: bool = False,
    label: str = "gate",
) -> RunResult:
    """Run *args* in ITS OWN process group and return only when the group is empty.

    Why a group and not ``subprocess.run`` alone: ``run`` returns when the
    direct child exits, and ``make`` exits the moment its recipe does, but
    the recipe's own children (xdist workers, a test's subprocesses, an
    ``e2e`` daemon under teardown) can outlive it by a moment, still holding
    the worktree as their cwd or still writing ``.coverage.*``/``reports/``
    into it, or still on the bed a lease is about to free. That moment is
    exactly when ``git worktree remove`` used to run, and a removal that
    races a writer fails (it blocked a push from ``main`` on 2026-09-03).
    ``start_new_session`` puts the child and every descendant that does not
    ``setsid`` itself into one group, and the run holds until it is empty.
    No deadline and no kill on purpose: a process that never exits holds the
    caller visibly, naming itself (as *label*), instead of racing the cleanup.
    It assumes a reaping init, since a zombie is still a group member; the dev
    VM (systemd) and CI (``ubuntu-latest`` VMs) both reap.

    The interrupt relay: the new session took the lanes out of the
    terminal's foreground group, so the Ctrl+C that reached the caller never
    reached them. The first interrupt forwards SIGINT to the whole group and
    waits, unbounded, for it to empty (pytest's single-Ctrl-C unwind runs the
    fixtures' teardown); then :class:`KeyboardInterrupt` is raised. A second
    interrupt during that wait means the operator has decided the run is dead:
    the group is SIGKILLed and waited for up to :data:`POST_KILL_DRAIN_S`,
    further interrupts ignored. A group still non-empty then raises
    :class:`UndrainedError` naming the pids, and the caller decides what it may
    still touch (nothing of the group's).

    The interrupts are :data:`STOP_SIGNALS`, BLOCKED for the whole run and taken
    one at a time between polls, never raised into the middle of a step. An
    exception raised from a signal handler can land anywhere: inside
    ``Popen.wait`` after it took its ``_waitpid_lock`` and before the block that
    releases it, which leaves the lock held and every later wait blocked while
    the lane's leader stays a zombie that keeps its group alive for good; or
    inside the relay itself, before the SIGINT went out, which leaves the lanes
    running while the caller thinks they are gone (#1955). One ``labq cancel``
    delivers two SIGTERMs about 0.05 ms apart, its ``killpg`` and the copy
    ``uv run`` forwards, which is how both happened (3 of 60 cancels hung, 2
    of 100 left the lane running). A blocked signal is pending until it is
    taken, and a second copy of a pending signal is the same one: the two
    SIGTERMs of a cancel are one interrupt. The lane starts with the caller's
    mask, not the blocked one.

    *capture* reads the child's stdout and stderr into one text (the
    :class:`RunResult`'s output); without it the child inherits the caller's
    stdio and the output is ``""``. *shell* runs *args* as one shell line.
    """
    from otto.utils import wait_for  # the one poll-until-deadline spelling

    caller_mask = signal.pthread_sigmask(signal.SIG_BLOCK, STOP_SIGNALS)
    try:
        # Not a `with`: Popen's exit would wait once more, unbounded, after an
        # undrained verdict; the pipe is closed here instead.
        proc = subprocess.Popen(  # noqa: S603 -- the gates' own lanes
            args,
            cwd=cwd,
            env=env,
            shell=shell,
            start_new_session=True,
            # The gates start no threads, so nothing can hold a lock across the fork.
            preexec_fn=lambda: signal.pthread_sigmask(signal.SIG_SETMASK, caller_mask),  # noqa: PLW1509
            stdout=subprocess.PIPE if capture else None,
            stderr=subprocess.STDOUT if capture else None,
        )
        pgid = proc.pid
        chunks: list[bytes] = []
        if proc.stdout is not None:
            os.set_blocking(proc.stdout.fileno(), False)
        read_all = proc.stdout is None
        interrupts = 0
        kill_deadline = 0.0
        reported_at = time.monotonic()

        def read_available() -> bool:
            """Read what the pipe holds now, for one pass at most; True once it reached its end.

            Bounded by :data:`_DRAIN_PASS_S` so a lane that keeps the pipe readable
            never keeps the poll from its interrupts: what is left is read next pass.
            """
            assert proc.stdout is not None  # noqa: S101 -- called only when capturing
            pass_ends = time.monotonic() + _DRAIN_PASS_S
            while time.monotonic() < pass_ends:
                try:
                    chunk = os.read(proc.stdout.fileno(), 65536)
                except BlockingIOError:
                    return False
                if not chunk:
                    return True
                chunks.append(chunk)
            return False

        def take_interrupts() -> None:
            nonlocal interrupts, kill_deadline
            while signal.sigtimedwait(STOP_SIGNALS, 0) is not None:
                interrupts += 1
                if interrupts == 1:
                    signal_group(pgid, signal.SIGINT)
                elif interrupts == 2:  # noqa: PLR2004 -- the second interrupt is the kill
                    kill_deadline = time.monotonic() + POST_KILL_DRAIN_S
                    kill_group(pgid)

        def done() -> bool:
            nonlocal read_all, reported_at
            take_interrupts()
            if not read_all:
                read_all = read_available()
            if read_all and proc.poll() is not None and not group_alive(pgid):
                return True
            now = time.monotonic()
            if kill_deadline and now >= kill_deadline:
                raise UndrainedError(pgid, group_members(pgid))
            if proc.returncode is not None and now - reported_at >= _LINGER_REPORT_INTERVAL_S:
                reported_at = now
                print(
                    f"{label}: the lanes returned but processes they spawned are still "
                    f"running; waiting for them before touching anything of theirs "
                    f"(pids: {group_members(pgid) or 'unknown'})",
                    flush=True,
                )
            return False

        try:
            wait_for(done, math.inf, interval=_POLL_S, on_timeout="never: the wait is unbounded")
        finally:
            if proc.stdout is not None:
                proc.stdout.close()
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, caller_mask)
    if interrupts:
        raise KeyboardInterrupt
    output = b"".join(chunks).decode(errors="replace")
    # What text mode gave: universal newlines.
    return RunResult(proc.returncode, output.replace("\r\n", "\n").replace("\r", "\n"))
