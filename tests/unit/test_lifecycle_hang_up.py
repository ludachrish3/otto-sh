"""The terminal otto runs in goes away: SIGHUP, in real processes on real terminals.

Each test runs a child interpreter and sends it real signals by PID, or closes
the real pty it controls. What must be stopped is a real command, started by
otto's own ssh session without a terminal and found again by otto's own stop:
only the ssh connection is a stand-in, over local processes. Its channel's
close stops nothing, as a server's does, so a command that is gone was stopped.

The child reports in a file, never on its streams: those are what some tests
take away. Every wait is for a line of that file, for the exit, or for a
process to be gone.
"""

import contextlib
import os
import secrets
import signal
import subprocess
import sys
from collections.abc import Callable, Generator
from pathlib import Path

import pytest

from otto import lifecycle
from otto.utils import wait_for
from scripts.process_group import process_state
from tests._fixtures.clock import LONG_DEADLINE
from tests._fixtures.controlling_pty import ControllingPty, spawn_on_controlling_pty
from tests._fixtures.marked_processes import kill_marked
from tests._fixtures.paths import CHECKOUT_ROOT

CHILD_PRELUDE = r"""
import asyncio, logging, os, signal, sys
from pathlib import Path
from unittest.mock import AsyncMock

from otto import lifecycle
from otto.host.element import Element
from otto.host.login_proxy import Cred
from otto.host.unix_host import UnixHost
from otto.host.local_host import LocalHost
from otto.invocation import acquire_boundary_waiting
from otto.logger.mode import LogMode
from otto.utils import wait_for, wait_for_async
from tests.unit.host.test_session_terminal_mode import _PipeConnection, _PipeProcess

home, mode = Path(sys.argv[1]), sys.argv[2]
deadline = 0.0 if "spent" in mode else 60.0
_report = os.open(home / "report", os.O_WRONLY | os.O_CREAT | os.O_APPEND)


def say(line):
    os.write(_report, (line + "\n").encode())


# What an ssh server does when a channel is closed: the command goes on.
_PipeProcess.close = lambda self: self._proc.stdin.close()
lifecycle.register_force_exit_hook(lambda: say("FORCED"))


class _Log(logging.Handler):
    def emit(self, record):
        say(f"LOG {record.getMessage()}")


logging.getLogger("otto.lifecycle").addHandler(_Log())


def observed_close(cls):
    close = cls.close

    async def observed(self):
        say("CLOSING")
        await close(self)
        say("CLOSED")

    cls.close = observed


observed_close(UnixHost)
observed_close(LocalHost)


def custom(signum, frame):
    say("CUSTOM")


def observed(cls):
    # The test waits for a delivery to have been handled, never for a while.
    handle = cls._on_signal

    def _on_signal(self, signum, *frame):
        try:
            handle(self, signum, *frame)
        finally:
            say(f"HANDLED {int(signum)}")

    cls._on_signal = _on_signal


observed(lifecycle._CommandRun)
observed(lifecycle.SyncPhaseGuard)

if "nohup" not in mode:  # the tests themselves may run under nohup
    signal.signal(signal.SIGHUP, signal.SIG_DFL)
if "custom" in mode:
    signal.signal(signal.SIGHUP, custom)
before = signal.getsignal(signal.SIGHUP)


async def go_on():
    # Ends at SIGUSR1, which the test sends after the signals it is about.
    told = asyncio.Event()
    asyncio.get_running_loop().add_signal_handler(signal.SIGUSR1, told.set)
    say("READY")
    await told.wait()


def on_a_host(body):
    async def run():
        host = UnixHost(
            ip="10.0.0.1",
            element=Element(name="box"),
            creds=[Cred(login="user", password="pass")],
            term="ssh",
            log=LogMode.QUIET,
        )
        host._connections.ssh = AsyncMock(return_value=_PipeConnection(home))
        await body(host)

    return run


async def started():
    path = home / "pid"
    await wait_for_async(
        lambda: path.exists() and path.read_text().endswith("\n"),
        30, interval=0.01, on_timeout="the command never ran",
    )
"""
"""What a child of these tests begins with, on its own for other files' children."""

_CHILD = (
    CHILD_PRELUDE
    + r"""

@on_a_host
async def command(host):
    try:
        await host.exec(f"echo $$ > {home}/pid; exec sleep 600", terminal=False)
    finally:
        # What a product's own cleanup does. On a terminal that is gone it
        # would fail here, and end the cleanup.
        print("printed while cleaning up", flush=True)
        print("and on stderr", file=sys.stderr, flush=True)
        say("CLEANED")


@on_a_host
async def unseen(host):
    # A print straight to the terminal, before the loop has handled the hang-up.
    await host.exec("true", terminal=False)
    try:
        if "stopped" in mode:
            say("STARTED")
            await asyncio.Event().wait()
    finally:
        # Taken here, then sent on, while this holds the loop. The kernel sends
        # it once writes fail; the terminal's POLLHUP comes a moment too early.
        signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGHUP})
        say("READY")
        signal.sigwaitinfo({signal.SIGHUP})
        signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGHUP})
        signal.raise_signal(signal.SIGHUP)
        print("printed on a terminal that is gone", flush=True)
        say("PRINTED")


async def waiting():
    await go_on()
    say("FINISHED")


async def slow_cleanup():
    try:
        say("STARTED")
        await asyncio.Event().wait()
    finally:
        await go_on()
        print("printed while cleaning up", flush=True)
        print("and on stderr", file=sys.stderr, flush=True)
        say("CLEANED")


def until_interrupted():
    # Not signal.pause(): a signal that lands just before that call sleeps with
    # it, its handler not run. A poll, as the phase itself has the wakeup fd.
    wait_for(lambda: False, 30, interval=0.01, on_timeout="no signal ended the wait")


if "phase" in mode:
    # No loop here: one would take the wakeup fd from the phase's watchdog.
    # Blocked before the watchdog exists, so that only sigwaitinfo takes it.
    if "slow" in mode:
        signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGUSR1})
    with lifecycle.sync_phase(deadline=deadline, what="probe") as guard:
        try:
            if "waits" in mode:
                asyncio.run(waiting())
            else:
                say("STARTED")
                until_interrupted()
        except KeyboardInterrupt:
            if "spent" in mode:
                until_interrupted()
            if "slow" in mode:
                say("READY")
                signal.sigwaitinfo({signal.SIGUSR1})
            print("printed while cleaning up", flush=True)
            say("CLEANED")
    status = 0 if guard.interrupted_signum is None else 128 + guard.interrupted_signum
else:
    status = 0
    body = {
        "command": command,
        "waits": waiting,
        "slow": slow_cleanup,
        "unseen": unseen,
    }
    try:
        lifecycle.run_command(body[mode.split("-")[0]](), teardown_deadline=deadline)
    except SystemExit as exc:
        status = exc.code
if signal.getsignal(signal.SIGHUP) is before:
    say("KEPT")
say(f"STATUS {status}")
sys.exit(status)
"""
)


_MARK = "OTTO_HANGUP_CHILD"


class _Child:
    """A running child, and the report it writes."""

    def __init__(self, home: Path, proc: "subprocess.Popen[bytes]", output: "Callable[[], str]"):
        self._home = home
        self.proc = proc
        self.output = output
        self.pty: ControllingPty | None = None

    def lines(self) -> list[str]:
        try:
            return (self._home / "report").read_text().split("\n")
        except FileNotFoundError:
            return []

    def wait_line(self, line: str, times: int = 1) -> None:
        def there() -> bool:
            if self.lines().count(line) >= times:
                return True
            assert self.proc.poll() is None, f"exited before {line}: {self.lines()} {self.output()}"
            return False

        wait_for(
            there,
            30,
            interval=0.01,
            on_timeout=lambda: f"never {line}: {self.lines()} {self.output()}",
        )

    def send(self, *signums: int) -> None:
        for signum in signums:
            self.proc.send_signal(signum)

    def command(self) -> int:
        """The pid of the command on the host, once it runs."""
        path = self._home / "pid"
        wait_for(
            lambda: path.exists() and path.read_text().endswith("\n"),
            30,
            interval=0.01,
            on_timeout=lambda: f"the command never ran: {self.lines()} {self.output()}",
        )
        return int(path.read_text())

    def close_terminal(self) -> None:
        """Close the terminal; the kernel sends the child, which leads its session, SIGHUP."""
        assert self.pty is not None
        self.pty._pty_open = False
        os.close(self.pty.controller)

    def exit_status(self) -> int:
        return self.proc.wait(timeout=30)


def _running(pid: int) -> bool:
    return process_state(pid) not in (None, "Z")


def _script(tmp_path: Path, source: str = _CHILD) -> Path:
    script = tmp_path / "child.py"
    script.write_text(source)
    return script


def _env() -> dict[str, str]:
    path = os.pathsep.join([str(CHECKOUT_ROOT / "src"), str(CHECKOUT_ROOT)])
    return {**os.environ, "PYTHONPATH": path, _MARK: secrets.token_hex(8)}


def _stop(child: _Child, env: dict[str, str]) -> None:
    """Kill the child and everything it started, which carries its mark."""
    if child.proc.poll() is None:
        child.proc.kill()
    child.proc.wait()
    kill_marked(_MARK, env[_MARK])


@contextlib.contextmanager
def _child(tmp_path: Path, mode: str, *prefix: str, source: str = _CHILD) -> Generator[_Child]:
    """Run the child in *mode*, its streams a file; *prefix* is what starts it (``nohup``)."""
    env = _env()
    out = tmp_path / "output"
    with out.open("wb") as sink:
        proc = subprocess.Popen(
            [*prefix, sys.executable, str(_script(tmp_path, source)), str(tmp_path), mode],
            stdin=subprocess.DEVNULL,
            stdout=sink,
            stderr=sink,
            env=env,
        )
    child = _Child(tmp_path, proc, out.read_text)
    try:
        yield child
    finally:
        _stop(child, env)


@contextlib.contextmanager
def _child_on_a_terminal(tmp_path: Path, mode: str, *prefix: str) -> Generator[_Child]:
    """Run the child in *mode* on a terminal of its own, which all its streams are.

    *prefix* is what starts it, as for :func:`_child`.
    """
    env = _env()
    pty = spawn_on_controlling_pty(
        [*prefix, sys.executable, str(_script(tmp_path)), str(tmp_path), mode], env=env
    )
    child = _Child(tmp_path, pty.proc, lambda: "")
    child.pty = pty
    try:
        yield child
    finally:
        _stop(child, env)
        pty.close()


@pytest.mark.parametrize("signum", [signal.SIGHUP, signal.SIGTERM], ids=["hup", "term"])
def test_a_hang_up_stops_the_running_command_as_a_term_does(tmp_path, signum):
    with _child(tmp_path, "command") as child:
        pid = child.command()
        child.send(signum)
        assert child.exit_status() == 128 + signum
        assert "CLEANED" in child.lines(), child.lines()
        assert "printed while cleaning up" in child.output(), "a file is not a terminal"
        assert not _running(pid), "the command on the host was left running"


def test_closing_the_terminal_stops_the_running_command_and_exits_129(tmp_path):
    with _child_on_a_terminal(tmp_path, "command") as child:
        pid = child.command()
        child.close_terminal()
        assert child.exit_status() == 129
        assert "CLEANED" in child.lines(), child.lines()
        assert "FORCED" not in child.lines()
        assert "KEPT" in child.lines(), "the signal's default effect was not given back"
        assert not _running(pid), "the command on the host was left running"


@pytest.mark.parametrize("mode", ["waits-nohup", "phase-waits-nohup"])
def test_nohup_keeps_otto_running_when_the_terminal_goes(tmp_path, mode):
    with _child(tmp_path, mode, "nohup") as child:
        child.wait_line("READY")
        child.send(signal.SIGHUP, signal.SIGUSR1)
        assert child.exit_status() == 0
        assert "FINISHED" in child.lines()
        assert "KEPT" in child.lines()


@pytest.mark.parametrize("mode", ["waits-custom", "phase-waits-custom"])
def test_a_handler_the_program_set_itself_is_the_one_that_runs(tmp_path, mode):
    with _child(tmp_path, mode) as child:
        child.wait_line("READY")
        child.send(signal.SIGHUP)
        child.wait_line("CUSTOM")
        child.send(signal.SIGUSR1)
        assert child.exit_status() == 0
        assert "FINISHED" in child.lines()
        assert "KEPT" in child.lines(), "the program's handler was not given back"


@pytest.mark.parametrize("mode", ["slow", "phase-slow"])
def test_a_second_hang_up_never_cuts_the_cleanup_short(tmp_path, mode):
    """Closing one terminal can send the signal twice: from the shell, and from the kernel."""
    with _child_on_a_terminal(tmp_path, mode) as child:
        child.wait_line("STARTED")
        child.close_terminal()
        child.wait_line("READY")  # the cleanup runs
        child.send(signal.SIGHUP)
        child.wait_line("HANDLED 1", times=2)
        child.send(signal.SIGUSR1)
        assert child.exit_status() == 129
        assert "CLEANED" in child.lines()
        assert "FORCED" not in child.lines()


@pytest.mark.parametrize("mode", ["slow", "phase-slow"])
def test_closing_the_terminal_after_ctrl_c_lets_the_cleanup_print_and_finish(tmp_path, mode):
    with _child_on_a_terminal(tmp_path, mode) as child:
        child.wait_line("STARTED")
        child.send(signal.SIGINT)
        child.wait_line("READY")
        child.close_terminal()
        child.wait_line("HANDLED 1")
        child.send(signal.SIGUSR1)
        assert child.exit_status() == 130, "the exit status names the first signal"
        assert "CLEANED" in child.lines()
        assert "FORCED" not in child.lines()


@pytest.mark.parametrize("mode", ["slow", "phase-slow"])
def test_closing_the_terminal_without_a_stderr_lets_the_cleanup_finish(tmp_path, mode):
    """Started with ``2>&-``, Python has no ``sys.stderr`` at all."""
    without_stderr = ["sh", "-c", 'exec "$@" 2>&-', "sh"]
    with _child_on_a_terminal(tmp_path, mode, *without_stderr) as child:
        child.wait_line("STARTED")
        child.close_terminal()
        child.wait_line("READY")
        child.wait_line("HANDLED 1")
        child.send(signal.SIGUSR1)
        assert child.exit_status() == 129
        assert "CLEANED" in child.lines()


@pytest.mark.parametrize(
    ("deliveries", "exits"),
    [
        ([signal.SIGHUP, signal.SIGHUP], []),
        ([signal.SIGINT, signal.SIGHUP], []),
        ([signal.SIGHUP, signal.SIGINT], [129]),
    ],
    ids=["hup-hup", "int-hup", "hup-int"],
)
def test_the_watchdog_counts_no_repeated_hang_up_on_its_own_channel(monkeypatch, deliveries, exits):
    """The signal numbers the interpreter writes, with no handler having run."""
    forced: list[int] = []
    monkeypatch.setattr(lifecycle, "_exit_past_shutdown", lambda code, _flush: forced.append(code))
    guard = lifecycle.SyncPhaseGuard(LONG_DEADLINE, "test", lambda: None)
    guard._signals = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)  # nohup may run the tests
    guard._wake_r, guard._wake_w = os.pipe()
    os.write(guard._wake_w, bytes(deliveries) + b"C")  # C: the phase completed
    guard._watch()
    os.close(guard._wake_w)
    if exits:
        os.close(guard._wake_r)  # the force path leaves it to the exit
    assert forced == exits


@pytest.mark.parametrize(("mode", "status"), [("unseen", 129), ("unseen-stopped", 130)])
def test_a_print_before_the_hang_up_is_handled_does_not_change_the_end(tmp_path, mode, status):
    """It fails and ends the body; the hosts are closed, and the signal is the story."""
    with _child_on_a_terminal(tmp_path, mode) as child:
        if mode == "unseen-stopped":
            child.wait_line("STARTED")
            child.send(signal.SIGINT)
        child.wait_line("READY")
        child.close_terminal()
        assert child.exit_status() == status, child.lines()
        assert "PRINTED" not in child.lines(), "the print reached something"
        assert "CLOSED" in child.lines()
        assert any("Input/output error" in line for line in child.lines()), child.lines()


@pytest.mark.parametrize("mode", ["slow", "phase-slow"])
def test_ctrl_c_after_a_hang_up_still_ends_the_cleanup_now(tmp_path, mode):
    with _child(tmp_path, mode) as child:
        child.wait_line("STARTED")
        child.send(signal.SIGHUP)
        child.wait_line("READY")
        child.send(signal.SIGINT)
        assert child.exit_status() == 129, "the exit status names the first signal"
        assert "FORCED" in child.lines()
        assert "CLEANED" not in child.lines()


@pytest.mark.parametrize("mode", ["slow-spent", "phase-spent"])
def test_a_spent_deadline_ends_the_cleanup_after_a_hang_up_too(tmp_path, mode):
    with _child(tmp_path, mode) as child:
        child.wait_line("STARTED")
        child.send(signal.SIGHUP)
        assert child.exit_status() == 129
        assert "FORCED" in child.lines()
        assert "CLEANED" not in child.lines()


def test_closing_the_terminal_ends_a_synchronous_phase_in_order(tmp_path):
    with _child_on_a_terminal(tmp_path, "phase") as child:
        child.wait_line("STARTED")
        child.close_terminal()
        assert child.exit_status() == 129
        assert child.lines()[:5] == ["STARTED", "HANDLED 1", "CLEANED", "KEPT", "STATUS 129"]
