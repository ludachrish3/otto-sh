"""The local host's double: the process otto starts, the signals it sends, and its filesystem.

The local host starts ``bash`` through the running loop's ``subprocess_exec``
and speaks its own process protocol to it. Here that call answers with a
transport and pipes of the double's own, driven by a :class:`~._shell.Shell`
as the user otto runs as, so no process is started. ``os.killpg`` and
``os.kill`` aimed at a double's process are recorded and answered from the
model; aimed at anything else they fall through to the real call, which the
audit hook turns into a fault before it is sent. Each double process has an
id above the largest a Linux kernel hands out, so a stray signal could not
reach a real group either.

The relay program a local terminal session starts does not run: the double
stands in for it, prints the shell id the relay would, and the record says
so with a note.

The user otto runs as is a world fact (``World.invoking``); the one name the
local host reads it through is answered from the world.

The local filesystem is real, inside a temporary directory made for each
call and removed after it: :func:`local_dir` gives its path.

Three otto functions are replaced outright while installed, because they read the
real ``/proc``: ``LocalSession._signal_children``, ``_pty_relay.parent_of`` and
``_pty_relay.kill_session``. Their stand-ins answer from the double's processes.
"""

import asyncio
import os
import shutil
import signal
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any

from ._install import Patch
from ._ledger import Ledger
from ._record import Recorder, register_steps
from ._shell import Shell
from ._world import World

PID_FLOOR = 2**22 + 1
"""Above ``pid_max``'s ceiling on Linux: no real process has an id this high."""

SHELL_ARGV = ("bash", "--norc", "--noprofile")
"""The one command a local session starts (or the relay starts for it)."""

SPAWN_OPTIONS = {"stdin", "stdout", "stderr", "cwd", "env", "start_new_session"}
"""The ``subprocess_exec`` options otto passes; any other is a fault."""


_IN_CALL = False
"""Whether a call is being made: set while installed."""
_DIRS: list[Path] = []
"""The current call's local directory, once something has asked for it."""


def make_local_dir() -> Path:
    """A new, empty directory for one call's local filesystem."""
    return Path(tempfile.mkdtemp(prefix="host-record-local-"))


def local_dir() -> Path:
    """The local filesystem of the call being made: a directory new for this call.

    Made the first time a call asks for it and removed when the call ends, so
    building the patches without installing them makes no directory.
    """
    if not _IN_CALL:
        raise Ledger().fault("local", "no call is being made: there is no local directory")
    if not _DIRS:
        _DIRS.append(make_local_dir())
    return _DIRS[0]


def _remove_local_dir() -> None:
    while _DIRS:
        shutil.rmtree(_DIRS.pop())


class _Pipe:
    """One end of a pipe of a double process, as asyncio's pipe transport is used."""

    def __init__(self, process: "_Process", fd: int) -> None:
        self.process = process
        self.fd = fd
        self.closing = False
        self.peer_closed = False
        """The process ended, so its end of this pipe is closed."""
        self.lost = False
        """The protocol was told the pipe is closed, as asyncio tells it once."""

    def write(self, data: bytes) -> None:
        """Typed into the shell; after the process ended, dropped as asyncio drops it.

        asyncio's unix write pipe transport marks itself closing when the peer
        closes its end, then drops every later ``write`` silently; the
        writer's ``drain()`` then raises ``ConnectionResetError('Connection
        lost')`` from the protocol, which this double's real protocol does.
        """
        with self.process.ledger.guarded("local stdin"):
            if self.fd == 0 and (self.peer_closed or self.process.shell.ended):
                self.process.double.recorder.step(
                    "process-write-refused", channel=self.process.group
                )
                return
            if self.fd != 0 or self.closing:
                raise self.process.ledger.fault("local", f"write on pipe {self.fd}")
            self.process.shell.write(data.decode())

    def is_closing(self) -> bool:
        return self.closing

    def close(self) -> None:
        if self.closing:
            return
        self.closing = True
        if self.fd == 0:
            self.process.input_closed()
        self.lost_next_turn()

    def lost_next_turn(self) -> None:
        """Closed by otto: asyncio closes the fd, then tells the protocol on a later turn."""
        asyncio.get_running_loop().call_soon(self.report_lost)

    def report_lost(self) -> None:
        """Tell the protocol this pipe is closed, once."""
        if self.lost:
            return
        self.lost = True
        self.process.protocol.pipe_connection_lost(self.fd, None)

    def pause_reading(self) -> None:
        """Modelled: the output arrives as the shell prints it, all of it."""

    def resume_reading(self) -> None:
        """Modelled: see :meth:`pause_reading`."""

    def get_write_buffer_size(self) -> int:
        return 0

    def __getattr__(self, name: str) -> Any:
        raise self.process.ledger.fault("local pipe", f"{name} is not modelled")


class _Process:
    """One process the local host started: a subprocess transport over a shell."""

    def __init__(self, double: "LocalDouble", number: int) -> None:
        self.double = double
        self.ledger = double.ledger
        self.number = number
        self.group = f"p{number}"
        self.pid = PID_FLOOR + number
        self.returncode: int | None = None
        self.closed = False
        self.protocol: Any = None
        self.pipes = {0: _Pipe(self, 0), 1: _Pipe(self, 1)}
        self.shell_pid: int | None = None
        """The relayed shell's id, which leads a session of its own; ``None`` on a pipe."""
        self.shell = Shell(
            double.world, double.recorder, double.ledger, user=double.invoking, channel=self.group
        )
        self.shell.on_output = self._flush

    # --- what asyncio's subprocess protocol and otto call ---

    def get_pid(self) -> int:
        return self.pid

    def get_returncode(self) -> int | None:
        return self.returncode

    def get_pipe_transport(self, fd: int) -> _Pipe | None:
        return self.pipes.get(fd)

    def is_closing(self) -> bool:
        return self.closed

    def close(self) -> None:
        with self.ledger.guarded("local transport close"):
            if self.closed:
                return
            self.closed = True
            if self.returncode is None:
                # A real transport's close kills a leader still running.
                self.double.recorder.step("process-close", channel=self.group)
                self.shell.end()
            # It also closes every pipe, each reported lost on a later turn.
            for pipe in self.pipes.values():
                pipe.closing = True
                pipe.lost_next_turn()

    def __getattr__(self, name: str) -> Any:
        raise self.ledger.fault("local process", f"{name} is not modelled")

    # --- the model ---

    def input_closed(self) -> None:
        """The shell's input ended: a shell exits on it."""
        if self.returncode is None:
            self.double.recorder.step("process-eof", channel=self.group)
            self.shell.end()

    def signalled(self, call: str, target: str, sig: int) -> None:
        """*sig* sent by *call* to this process's *target*: ``group``, ``leader`` or ``shell``."""
        name = signal.Signals(sig).name if sig else "0"
        self.double.recorder.step(
            "process-signal", channel=self.group, call=call, target=target, signal=name
        )
        if sig == 0:
            if self.returncode is not None:
                raise ProcessLookupError(self.pid)
            return
        if sig not in (signal.SIGTERM, signal.SIGKILL, signal.SIGINT):
            raise self.ledger.fault("local", f"signal {name} is not modelled")
        if self.returncode is not None:
            raise ProcessLookupError(self.pid)
        if sig != signal.SIGINT:
            self.shell.end()

    def _flush(self) -> None:
        out = self.shell.read_available()
        if out and self.protocol is not None and self.returncode is None:
            self.protocol.pipe_data_received(1, out)
        if self.shell.ended and self.returncode is None:
            self.returncode = 0 if not self.ledger.faults else 1
            asyncio.get_running_loop().call_soon(self._exited)

    def _exited(self) -> None:
        stdin = self.pipes[0]
        if not stdin.closing:
            # The peer closed the pipe: closing at once, its loss reported on a later turn.
            stdin.closing = stdin.peer_closed = True
            stdin.report_lost()
        self.pipes[1].report_lost()
        self.protocol.process_exited()


class LocalDouble:
    """Every process and signal of one call on the local host."""

    def __init__(self, world: World, recorder: Recorder, ledger: Ledger) -> None:
        self.world = world
        self.recorder = recorder
        self.ledger = ledger
        self.processes: dict[int, _Process] = {}
        self.shells: dict[int, _Process] = {}
        """A relayed shell's id to the process (the stood-in relay) it runs under."""
        self.real_killpg: Callable[[int, int], None] = os.killpg
        self.real_kill: Callable[[int, int], None] = os.kill

    @property
    def invoking(self) -> str:
        """The user otto runs as, from the world; a fault where the world names none."""
        name = self.world.invoking
        if not name:
            raise self.ledger.fault("local", "the world names no user otto runs as")
        return name

    def process_user(self) -> str | None:
        with self.ledger.guarded("local process_user"):
            return self.invoking

    async def subprocess_exec(
        self, protocol_factory: Callable[[], Any], *argv: str, **kwargs: Any
    ) -> tuple[_Process, Any]:
        with self.ledger.guarded("local subprocess_exec"):
            return self._spawn(protocol_factory, argv, kwargs)

    def _spawn(
        self, protocol_factory: Callable[[], Any], argv: tuple[str, ...], kwargs: dict[str, Any]
    ) -> tuple[_Process, Any]:
        unknown = sorted(set(kwargs) - SPAWN_OPTIONS)
        if unknown:
            raise self.ledger.fault("local", f"subprocess_exec options not modelled: {unknown!r}")
        if kwargs.get("start_new_session") is not True:
            raise self.ledger.fault("local", "a process outside a session of its own")
        if kwargs.get("stdin") != asyncio.subprocess.PIPE or kwargs.get("stdout") != (
            asyncio.subprocess.PIPE
        ):
            raise self.ledger.fault("local", f"pipes not modelled: {kwargs!r}")
        if kwargs.get("stderr") != asyncio.subprocess.STDOUT:
            raise self.ledger.fault("local", "stderr apart from stdout is not modelled")
        if kwargs.get("cwd") is not None or kwargs.get("env") is not None:
            raise self.ledger.fault("local", "a cwd or env for the process is not modelled")
        relayed = _relayed(argv)
        shell_argv = relayed if relayed is not None else argv
        if shell_argv != SHELL_ARGV:
            raise self.ledger.fault("local", f"starting {argv!r} is not modelled")
        number = len(self.processes) + 1
        process = _Process(self, number)
        self.recorder.step(
            "process-start",
            channel=process.group,
            argv=list(shell_argv),
            terminal=relayed is not None,
            **{"as": process.shell.user},
        )
        protocol = protocol_factory()
        process.protocol = protocol
        protocol.connection_made(process)
        self.processes[process.pid] = process
        if relayed is not None:
            from otto.host._pty_relay import PID_MARK

            self.recorder.note(
                "relay-stood-in", group=process.group, why="the terminal relay does not run"
            )
            process.shell_pid = PID_FLOOR + 2**20 + number
            self.shells[process.shell_pid] = process
            protocol.pipe_data_received(1, f"{PID_MARK}{process.shell_pid}\n".encode())
        return process, protocol

    def killpg(self, pgid: int, sig: int) -> None:
        process = self.processes.get(pgid)
        if process is None:
            self.real_killpg(pgid, sig)  # the audit hook refuses it before it is sent
            return
        with self.ledger.guarded("local killpg", (ProcessLookupError,)):
            process.signalled("killpg", "group", sig)

    def kill(self, pid: int, sig: int) -> None:
        process = self.processes.get(pid) or self.shells.get(pid)
        if process is None:
            self.real_kill(pid, sig)  # the audit hook refuses it before it is sent
            return
        target = "leader" if pid == process.pid else "shell"
        with self.ledger.guarded("local kill", (ProcessLookupError,)):
            process.signalled("kill", target, sig)

    def parent_of(self, pid: int) -> int | None:
        """A relayed shell's parent is its relay while the relay runs; any other id faults."""
        with self.ledger.guarded("local parent_of"):
            process = self.shells.get(pid)
            if process is None:
                raise self.ledger.fault("local", f"parent_of({pid}) of a process not modelled")
            self.recorder.step("process-parent", channel=process.group)
            return process.pid if process.returncode is None else None

    def kill_session(self, sid: int) -> None:
        """``KILL`` every process of a relayed shell's session; any other session faults."""
        with self.ledger.guarded("local kill_session"):
            process = self.shells.get(sid)
            if process is None:
                raise self.ledger.fault("local", f"kill_session({sid}) of a session not modelled")
            self.recorder.step(
                "process-signal",
                channel=process.group,
                call="kill_session",
                target="session",
                signal="SIGKILL",
            )
            if process.returncode is None:
                process.shell.end()

    def signal_children(self, parent_pid: int, sig: int) -> None:
        """Signal the children of a pipe shell: the model's shell has none to signal."""
        with self.ledger.guarded("local signal_children"):
            process = self.processes.get(parent_pid)
            if process is None:
                raise self.ledger.fault("local", f"children of {parent_pid} are not modelled")
            name = signal.Signals(sig).name
            self.recorder.step(
                "process-signal",
                channel=process.group,
                call="children",
                target="children",
                signal=name,
            )


def _relayed(argv: tuple[str, ...]) -> tuple[str, ...] | None:
    """The shell's argv when *argv* starts the terminal relay, else ``None``."""
    # The interpreter, -I, the relay, GRACE and TERM come before the shell.
    starts_relay = len(argv) > 5 and argv[0] == sys.executable and argv[1] == "-I"
    if starts_relay and Path(argv[2]).name == "_pty_relay.py":
        return tuple(argv[5:])
    return None


def register() -> None:
    """The steps this double records."""
    register_steps(
        "process-start",
        "process-signal",
        "process-eof",
        "process-close",
        "process-parent",
        "process-write-refused",
    )


def patches(world: World, recorder: Recorder, ledger: Ledger) -> list[Patch]:
    """Replace the process start, the signals, what otto reads of a process, and the user.

    Called from a running event loop (``installed()`` always is): the loop's
    ``subprocess_exec`` is patched on that loop's class. Without one it
    faults.
    """
    from otto.host import _pty_relay, local_host
    from otto.host.session import LocalSession

    register()
    try:
        loop_type = type(asyncio.get_running_loop())
    except RuntimeError:
        raise ledger.fault("local", "patches() needs a running event loop") from None
    double = LocalDouble(world, recorder, ledger)

    module: ModuleType = sys.modules[__name__]
    return [
        Patch(loop_type, "subprocess_exec", double.subprocess_exec),
        Patch(os, "killpg", double.killpg),
        Patch(os, "kill", double.kill),
        Patch(_pty_relay, "parent_of", double.parent_of),
        Patch(_pty_relay, "kill_session", double.kill_session),
        Patch(LocalSession, "_signal_children", staticmethod(double.signal_children)),
        Patch(local_host, "process_user", double.process_user),
        Patch(module, "_IN_CALL", True, on_exit=_remove_local_dir),
    ]
