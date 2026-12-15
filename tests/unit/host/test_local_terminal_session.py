"""The local host's named sessions are terminals by default; its ``run`` and ``exec`` read a pipe.

The shell reads a pseudo-terminal that a small relay process gives it, while
otto talks to the relay over pipes. These drive real ``bash`` shells on this
machine: the mode is chosen and kept per session, the command-output contract
holds as on a pipe, a timed-out command is interrupted, closing the session
(and killing its relay outright) leaves nothing it started running, a line
over the terminal's canonical line is refused before anything is typed, and
no shell history is written. The relay alone is driven as a plain process.
Creating a local session on Windows is refused before anything is spawned.

A process is "gone" when it runs nothing more: no longer listed, or a zombie
(``scripts.process_group.process_state``), polled without blocking the loop.
"""

import asyncio
import contextlib
import os
import re
import signal
import subprocess
import sys
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest
import pytest_asyncio
from pydantic import SecretStr

from otto import AppShell
from otto.host import _pty_relay, process_stop
from otto.host import session as session_module
from otto.host.errors import (
    SessionNameInUseError,
    UnsupportedOnUserlandError,
    UnsupportedOptionError,
)
from otto.host.host import _EXEC_REAP_TIMEOUT
from otto.host.local_host import LocalHost
from otto.host.session import (
    LaunchStarted,
    LocalSession,
    typed_line_budget,
    typed_line_ceiling,
)
from otto.utils import Status, wait_for, wait_for_async
from scripts.process_group import process_state
from tests._fixtures.clock import LONG_DEADLINE, expired_once
from tests.conftest import active_context

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="no pseudo-terminals on Windows")

PROBE = "test -t 0 && echo yes || echo no"


@pytest_asyncio.fixture
async def host() -> AsyncIterator[LocalHost]:
    h = LocalHost()
    try:
        yield h
    finally:
        await h.close()


@pytest.fixture
def short_grace(monkeypatch: pytest.MonkeyPatch) -> None:
    """The local stop's grace, which the relay is handed too, shrunk through its one knob."""
    monkeypatch.setattr(process_stop, "_EXEC_REAP_TIMEOUT", 0.5)


def _running(pid: int) -> bool:
    return process_state(pid) not in (None, "Z")


async def _gone(pid: int, what: str) -> None:
    await wait_for_async(
        lambda: not _running(pid), 10.0, interval=0.01, on_timeout=f"{what} ({pid}) still runs"
    )


def _kill(pids: "list[int]") -> None:
    for pid in pids:
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGKILL)


async def _pid_in(path: Path) -> int:
    await wait_for_async(
        lambda: path.exists() and path.read_text().strip().isdigit(),
        10.0,
        interval=0.01,
        on_timeout=f"{path} was never written",
    )
    return int(path.read_text())


@pytest.mark.asyncio
async def test_named_sessions_read_a_terminal_unless_asked_not_to_and_run_and_exec_a_pipe(
    host: LocalHost,
) -> None:
    tty = await host.open_session("tty")
    pipe = await host.open_session("pipe", terminal=False)
    assert tty.reads_a_terminal
    assert not pipe.reads_a_terminal
    assert (await tty.run(PROBE)).only.output == "yes"
    assert (await pipe.run(PROBE)).only.output == "no"
    assert (await host.run(PROBE)).only.output == "no"
    assert (await host.run(PROBE, terminal=False)).only.output == "no"
    assert (await host.exec(PROBE)).output == "no"


@pytest.mark.asyncio
async def test_the_same_name_in_the_other_mode_is_refused(host: LocalHost) -> None:
    await host.open_session("tty")
    await host.open_session("pipe", terminal=False)
    with pytest.raises(SessionNameInUseError, match=r"'tty' is already open"):
        await host.open_session("tty", terminal=False)
    with pytest.raises(SessionNameInUseError, match=r"'pipe' is already open"):
        await host.open_session("pipe", terminal=True)


@pytest.mark.parametrize("verb", ["run", "exec"])
@pytest.mark.asyncio
async def test_run_and_exec_refuse_a_terminal(host: LocalHost, verb: str) -> None:
    with pytest.raises(UnsupportedOptionError, match=r"read a pipe; a session from open_session"):
        await getattr(host, verb)("true", terminal=True)


@pytest.mark.parametrize(
    "cmd",
    [
        "printf 'one\\ntwo\\n\\nthree'",
        "printf 'a\\tb\\n'",
        "echo out; false",
        "exit_with() { return $1; }; echo seven; exit_with 7",
        "printf ''",
    ],
)
@pytest.mark.asyncio
async def test_output_and_status_match_a_pipe_session(host: LocalHost, cmd: str) -> None:
    tty = await host.open_session("tty")
    pipe = await host.open_session("pipe", terminal=False)
    on_tty, on_pipe = (await tty.run(cmd)).only, (await pipe.run(cmd)).only
    assert (on_tty.output, on_tty.retcode, on_tty.status) == (
        on_pipe.output,
        on_pipe.retcode,
        on_pipe.status,
    )


@pytest.mark.asyncio
async def test_a_timed_out_command_is_interrupted_and_the_session_runs_on(
    host: LocalHost, tmp_path: Path
) -> None:
    """The timeout ends the command itself (its process is gone), and the shell runs on.

    The timeout expires once ``sh`` has written its pid file, so it always
    lands on a running command, however loaded the machine; what is asserted
    is the outcome, not its timing.
    """
    pid_file = tmp_path / "pid"
    tty = await host.open_session("tty")
    run = tty.run(f"sh -c 'echo $$ > {pid_file}; exec sleep 300'", timeout=LONG_DEADLINE)
    timed_out = (await expired_once(_pid_in(pid_file), run)).only
    pid = await _pid_in(pid_file)
    try:
        assert timed_out.status is Status.Error, timed_out
        assert timed_out.timed_out
        await _gone(pid, "the timed-out command")
        assert tty.alive
        assert (await tty.run("echo after")).only.output == "after"
    finally:
        _kill([pid])


@pytest.mark.asyncio
async def test_closing_the_session_leaves_no_application_running(host: LocalHost) -> None:
    tty = await host.open_session("tty")
    await tty.send("python3 -c 'import os, time; print(\"pid\", os.getpid()); time.sleep(300)'\n")
    seen = await tty.expect(r"pid (\d+)\r?\n", timeout=10.0)
    pid = int(seen.split("pid ")[-1].split()[0])
    try:
        await tty.close()
        await _gone(pid, "the application")
    finally:
        _kill([pid])


@pytest.mark.asyncio
async def test_closing_the_session_runs_a_foreground_program_s_term_trap(
    host: LocalHost, tmp_path: Path
) -> None:
    """``TERM`` first, with the grace: the trap runs before any hangup or ``KILL``."""
    marker = tmp_path / "trapped"
    tty = await host.open_session("tty")
    await tty.send(
        f'sh -c \'trap "echo ran > {marker}; exit 0" TERM; echo ready; '
        "while :; do sleep 1 & wait $!; done'\n"
    )
    await tty.expect(r"ready\r?\n", timeout=10.0)
    await tty.close()
    assert marker.read_text().strip() == "ran"


@pytest.mark.asyncio
async def test_closing_the_session_stops_a_background_job_that_ignores_hup_and_term(
    host: LocalHost, short_grace: None
) -> None:
    """A job in a process group of its own is still in the shell's session, which the stop ends."""
    tty = await host.open_session("tty")
    started = await tty.run("trap '' HUP TERM; sleep 300 & echo $!")
    pid = int(started.only.output.split()[-1])
    try:
        await tty.close()
        await _gone(pid, "a background job")
    finally:
        _kill([pid])


_DETACHED = (
    "(sleep 300 & echo $! > {d}/sub); "
    "nohup sleep 300 >/dev/null 2>&1 & echo $! > {d}/nohup; "
    "sleep 300 >/dev/null 2>&1 & echo $! > {d}/disown; disown"
)


async def _detached_jobs(tty: "object", d: Path) -> "list[int]":
    await tty.run(_DETACHED.format(d=d))  # type: ignore[attr-defined]
    return [await _pid_in(d / name) for name in ("sub", "nohup", "disown")]


async def _exit_delivered(proc: "asyncio.subprocess.Process") -> None:
    """Let the loop learn that an abandoned session's relay ended.

    ``_abandon`` kills the relay and awaits nothing (it serves a loop that will
    not run again). Its exit reaches the subprocess object only through the
    loop; a test whose loop closes first leaves that object with no exit
    status, and collecting it later warns "subprocess ... is still running".
    """
    await asyncio.wait_for(proc.wait(), 10.0)


@pytest.mark.asyncio
async def test_abandoning_a_terminal_session_kills_what_its_shell_started(
    host: LocalHost, tmp_path: Path
) -> None:
    """A relay killed outright stops nothing; otto sweeps the shell's session itself."""
    tty = await host.open_session("tty")
    pids = await _detached_jobs(tty, tmp_path)
    inner = tty._session
    assert isinstance(inner, LocalSession)
    relay = inner._process
    assert relay is not None
    try:
        inner._abandon()
        for pid in pids:
            await _gone(pid, "a job the shell started")
    finally:
        _kill(pids)
        await _exit_delivered(relay)


@pytest.mark.asyncio
async def test_a_close_that_has_to_kill_the_relay_kills_what_its_shell_started(
    host: LocalHost, tmp_path: Path, short_grace: None
) -> None:
    """The relay is frozen, so the ``TERM`` cannot reach it and the close's ``KILL`` leg runs."""
    tty = await host.open_session("tty")
    pids = await _detached_jobs(tty, tmp_path)
    inner = tty._session
    assert isinstance(inner, LocalSession)
    assert inner._pid is not None
    os.kill(inner._pid, signal.SIGSTOP)
    try:
        await tty.close()
        for pid in pids:
            await _gone(pid, "a job the shell started")
    finally:
        _kill(pids)


@pytest.mark.asyncio
async def test_a_local_terminal_session_writes_no_shell_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("HISTFILE", raising=False)
    h = LocalHost()
    try:
        await h.run("echo one")
        await h.exec("echo two")
        tty = await h.open_session("tty")
        await tty.run("echo three")
    finally:
        await h.close()
    history = tmp_path / ".bash_history"
    assert not history.exists() or history.read_text() == ""


def _local_budget() -> int:
    """The longest command line a local terminal ``run`` may type, from the one decision."""
    return typed_line_budget(None, echoes=False, local_terminal=True)


@pytest.mark.asyncio
async def test_a_line_one_under_the_terminal_s_ceiling_arrives_intact(host: LocalHost) -> None:
    named = await host.open_session("tty")
    tail = "; echo ${#x}"
    pad = _local_budget() - 1 - len("x=") - len(tail)
    assert (await named.run("x=" + "y" * pad + tail)).only.output == str(pad)


@pytest.mark.asyncio
async def test_a_line_over_the_terminal_s_ceiling_is_refused_and_nothing_is_typed(
    host: LocalHost, monkeypatch: pytest.MonkeyPatch
) -> None:
    named = await host.open_session("tty")
    typed: list[str] = []
    real = LocalSession.write_transport

    async def spy(self: LocalSession, *, data: object) -> None:
        typed.append(str(data))
        await real(self, data=data)  # type: ignore[arg-type]

    monkeypatch.setattr(LocalSession, "write_transport", spy)
    with pytest.raises(UnsupportedOnUserlandError, match=r"terminal=False"):
        await named.run("x=" + "y" * (_local_budget() + 1))
    assert typed == []


@pytest.mark.asyncio
async def test_the_pipe_sessions_take_a_100000_character_line(host: LocalHost) -> None:
    cmd = "x=" + "y" * 100_000 + "; echo ${#x}"
    pipe = await host.open_session("pipe", terminal=False)
    assert (await pipe.run(cmd)).only.output == "100000"
    assert (await host.run(cmd)).only.output == "100000"
    assert (await host.exec(cmd)).output == "100000"


@pytest.fixture
def off_posix(monkeypatch: pytest.MonkeyPatch) -> "Iterator[list[object]]":
    """This platform as one that runs no local shells, through the one seam; spawns recorded."""
    spawned: list[object] = []

    async def no_spawn(self: LocalSession) -> None:  # pragma: no cover — must not run
        spawned.append(self)

    monkeypatch.setattr(session_module, "_runs_local_shells", lambda: False)
    monkeypatch.setattr(LocalSession, "open_transport", no_spawn)
    return spawned


@pytest.mark.parametrize(
    ("entry", "terminal"),
    [
        *(
            (entry, terminal)
            for entry in ("run", "exec", "open_session")
            for terminal in (None, False)
        ),
        ("an AppShell on the host", None),  # takes no terminal choice
    ],
)
@pytest.mark.asyncio
async def test_a_local_session_is_refused_off_posix(
    off_posix: "list[object]", entry: str, terminal: "bool | None"
) -> None:
    from otto import AppShell

    class _App(AppShell):
        launch = "app"
        prompt = re.compile(r"app> \Z")

    h = LocalHost()

    async def enter() -> None:
        if entry == "run":
            await h.run("true", terminal=terminal)
        elif entry == "exec":
            await h.exec("true", terminal=terminal)
        elif entry == "open_session":
            await h.open_session("s", terminal=terminal)
        else:
            async with _App(h):
                pytest.fail("the body must not run off POSIX")

    try:
        with pytest.raises(UnsupportedOnUserlandError, match=r"need Linux or macOS"):
            await enter()
    finally:
        await h.close()
    assert off_posix == []


@pytest.mark.asyncio
async def test_a_background_job_outlives_an_exec_that_ends_on_its_input(host: LocalHost) -> None:
    """As on a pipe: an ``exec``'s session ends on the end of its input, sending no stop."""
    started = await host.exec("sleep 300 >/dev/null 2>&1 & echo $!")
    pid = int(started.output.split()[-1])
    try:
        assert _running(pid)
    finally:
        _kill([pid])


# --- the relay alone ---------------------------------------------------------


def _relay_argv(*argv: str) -> "list[str]":
    return [sys.executable, "-I", _pty_relay.__file__, str(_EXEC_REAP_TIMEOUT), "dumb", *argv]


def _relay(*argv: str, stdin: bytes) -> "subprocess.CompletedProcess[bytes]":
    return subprocess.run(
        _relay_argv(*argv), input=stdin, capture_output=True, timeout=60, check=False
    )


def test_the_relay_prints_the_shell_s_pid_then_passes_the_exit_status_through() -> None:
    done = _relay("sh", "-c", "test -t 0 && echo tty; echo $$; exit 5", stdin=b"")
    assert done.returncode == 5
    first, rest = done.stdout.split(b"\n", 1)
    assert b"tty" in rest
    assert first.startswith(_pty_relay.PID_MARK.encode())
    assert first[len(_pty_relay.PID_MARK) :].decode() in rest.decode()


def test_the_end_of_the_relay_s_input_ends_an_idle_shell() -> None:
    done = _relay("bash", "--norc", "--noprofile", stdin=b"echo hello\n")
    assert done.returncode == 0
    assert b"hello" in done.stdout


def test_the_relay_reads_ps_output_as_two_columns() -> None:
    """``ps -o pid= -o stat=``: a pid and a state per line; a ``Z`` state is a zombie."""
    listed = "  101 Ss\n  202 Z+\n\n  303 R\n"
    assert _pty_relay._parse_ps(listed) == {101: False, 202: True, 303: False}


def test_the_relay_asks_ps_for_one_column_per_option(monkeypatch: pytest.MonkeyPatch) -> None:
    """POSIX ps reads all after a first ``=`` as one header: each column gets its own -o."""
    asked: list[list[str]] = []

    def fake_run(argv: "list[str]", **_: object) -> "subprocess.CompletedProcess[str]":
        asked.append(argv)
        return subprocess.CompletedProcess(argv, 0, stdout="  7 S\n  8 Z\n", stderr="")

    monkeypatch.setattr(_pty_relay, "_PROC", Path("/nonexistent-proc"))
    monkeypatch.setattr(subprocess, "run", fake_run)
    assert _pty_relay._all_pids() == {7: False, 8: True}
    assert asked == [["ps", "-A", "-o", "pid=", "-o", "stat="]]


def _started(*argv: str) -> "subprocess.Popen[bytes]":
    proc = subprocess.Popen(
        _relay_argv(*argv), stdin=subprocess.PIPE, stdout=subprocess.PIPE, start_new_session=True
    )
    assert proc.stdout is not None
    assert proc.stdout.readline().startswith(_pty_relay.PID_MARK.encode())  # the shell's pid
    return proc


def _ends(proc: "subprocess.Popen[bytes]") -> int:
    """The relay's exit status; a relay that never ends fails the test, after 60 s."""
    try:
        return proc.wait(timeout=60)
    finally:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
        for pipe in (proc.stdin, proc.stdout):
            if pipe is not None:
                pipe.close()


def test_a_relay_blocked_on_a_full_stdout_stops_on_term() -> None:
    """Nobody reads its output, so its write blocks; ``TERM`` still stops it."""
    proc = _started("yes")
    seen: list[int] = []

    def blocked() -> bool:
        # The pipe holds most of its buffer and no longer grows: the relay's
        # write is blocked on it.
        seen.append(_pipe_held(proc))
        return len(seen) > 1 and seen[-1] == seen[-2] > 32768

    wait_for(blocked, 30.0, interval=0.05, on_timeout="the relay's stdout never filled")
    proc.send_signal(signal.SIGTERM)
    _ends(proc)


def _pipe_held(proc: "subprocess.Popen[bytes]") -> int:
    """Bytes the relay's stdout pipe holds (``FIONREAD``)."""
    import fcntl
    import struct
    import termios

    assert proc.stdout is not None
    return struct.unpack("i", fcntl.ioctl(proc.stdout.fileno(), termios.FIONREAD, b"\0" * 4))[0]


def test_a_relay_whose_stdout_is_gone_stops_the_shell_s_session(tmp_path: Path) -> None:
    """A broken stdout takes the stop's path: what the shell started is stopped, no flush error."""
    pid_file = tmp_path / "pid"
    proc = _started(
        "sh",
        "-c",
        # The job ignores the hangup, so only the relay's stop can end it.
        f"(trap '' HUP; sleep 300 & echo $! > {pid_file}); while :; do echo x; sleep 0.05; done",
    )
    pid = asyncio.run(_pid_in(pid_file))
    try:
        assert proc.stdout is not None
        proc.stdout.close()
        status = _ends(proc)
        assert status != 120
        wait_for(lambda: not _running(pid), 10.0, interval=0.01, on_timeout="(sleep &) survived")
    finally:
        _kill([pid])


def test_a_relay_whose_terminal_ended_while_the_shell_runs_still_stops(tmp_path: Path) -> None:
    """The shell closed its terminal and runs on: the relay waits for its end or a stop."""
    pid_file = tmp_path / "pid"
    proc = _started(
        "sh", "-c", f"exec </dev/null >/dev/null 2>&1; echo $$ > {pid_file}; exec sleep 300"
    )
    pid = asyncio.run(_pid_in(pid_file))
    try:
        proc.send_signal(signal.SIGTERM)
        _ends(proc)
        wait_for(lambda: not _running(pid), 10.0, interval=0.01, on_timeout="the shell survived")
    finally:
        _kill([pid])


# --- every typed path judges its line: send, an app shell's cmd and launch ---


def _ceiling() -> int:
    """The local terminal's canonical line, from the one decision."""
    return typed_line_ceiling(None, echoes=False, local_terminal=True)


@pytest.fixture
def typed(monkeypatch: pytest.MonkeyPatch) -> "list[str]":
    """Every write to a local session's transport, recorded and passed on."""
    seen: list[str] = []
    real = LocalSession.write_transport

    async def spy(self: LocalSession, *, data: object) -> None:
        seen.append(data.get_secret_value() if isinstance(data, SecretStr) else str(data))
        await real(self, data=data)  # type: ignore[arg-type]

    monkeypatch.setattr(LocalSession, "write_transport", spy)
    return seen


class _Py(AppShell):
    """``python3`` as a user types it; it prompts only on a terminal."""

    launch = "python3"
    prompt = re.compile(r">>> \Z")
    quit_cmd = "exit()"


@pytest.mark.asyncio
async def test_an_app_shell_s_session_reads_a_terminal(host: LocalHost) -> None:
    async with _Py(host, timeout=10.0) as py:
        assert (await py.cmd("import os; print(os.isatty(0))")).output == "True"


@pytest.mark.parametrize("secret", [False, True])
@pytest.mark.asyncio
async def test_a_send_one_over_the_ceiling_is_refused_and_nothing_is_typed(
    host: LocalHost, typed: "list[str]", secret: bool
) -> None:
    tty = await host.open_session("tty")
    typed.clear()
    line = "q" * (_ceiling() + 1)
    with pytest.raises(UnsupportedOnUserlandError, match=r"terminal=False") as refused:
        await tty.send(SecretStr(line) if secret else line + "\n")
    assert typed == []
    assert line not in str(refused.value)


@pytest.mark.parametrize("secret", [False, True])
@pytest.mark.asyncio
async def test_an_expects_answer_one_over_the_ceiling_is_refused_and_nothing_is_typed(
    host: LocalHost, typed: "list[str]", secret: bool
) -> None:
    """Judged with ``send``'s check before the command is typed; a secret is never shown."""
    tty = await host.open_session("tty")
    typed.clear()
    answer = "q" * (_ceiling() + 1)
    with pytest.raises(UnsupportedOnUserlandError, match=r"terminal=False") as refused:
        await tty.run(
            "read -r a; echo ${#a}",
            expects=[(r"never", SecretStr(answer) if secret else answer + "\n")],
            timeout=5.0,
        )
    assert typed == []
    assert answer not in str(refused.value)


@pytest.mark.asyncio
async def test_under_a_dry_run_an_over_long_send_and_run_are_declined_alike(
    host: LocalHost, typed: "list[str]"
) -> None:
    """A handle opened live, then used under a dry run: both decline before any refusal."""
    tty = await host.open_session("tty")
    typed.clear()
    line = "q" * (_ceiling() + 1)
    with active_context(dry_run=True):
        await tty.send(line + "\n")
        assert (await tty.run(line)).only.status is Status.NotRun
    assert typed == []


@pytest.mark.asyncio
async def test_a_send_of_several_lines_is_judged_per_line(
    host: LocalHost, typed: "list[str]"
) -> None:
    """Two lines, each within the ceiling, longer than it together: carried, as ``run`` does."""
    tty = await host.open_session("tty")
    pad = _ceiling() - len("x=")
    await tty.send("x=" + "y" * pad + "\necho ${#x}\n")
    await tty.expect(rf"(?<!\d){pad}\r?\n", timeout=10.0)
    typed.clear()
    with pytest.raises(UnsupportedOnUserlandError):
        await tty.send("echo short\n" + "q" * (_ceiling() + 1) + "\n")
    assert typed == []


@pytest.mark.asyncio
async def test_a_send_one_under_the_ceiling_arrives_intact(host: LocalHost) -> None:
    tty = await host.open_session("tty")
    tail = "; echo ${#x}"
    pad = _ceiling() - 1 - len("x=") - len(tail)
    await tty.send("x=" + "y" * pad + tail + "\n")
    await tty.expect(rf"(?<!\d){pad}\r?\n", timeout=10.0)


@pytest.mark.asyncio
async def test_a_pipe_session_s_send_carries_6000_characters(host: LocalHost) -> None:
    pipe = await host.open_session("pipe", terminal=False)
    await pipe.send("x=" + "y" * 6000 + "; echo ${#x}\n")
    await pipe.expect(r"6000\n", timeout=10.0)


@pytest.mark.asyncio
async def test_an_app_shell_cmd_one_over_the_ceiling_is_refused_and_nothing_is_typed(
    host: LocalHost, typed: "list[str]"
) -> None:
    async with _Py(host, timeout=10.0) as py:
        typed.clear()
        with pytest.raises(UnsupportedOnUserlandError, match=r"terminal=False"):
            await py.cmd("z" * (_ceiling() + 1))
        assert typed == []
        # One under: the line arrives whole (the newline makes it one over the text).
        n = _ceiling() - 1 - len("len('')")
        assert (await py.cmd(f"len('{'z' * n}')")).output == f"{n}"


@pytest.mark.asyncio
async def test_an_app_shell_launch_one_over_the_ceiling_is_refused_and_nothing_is_typed(
    host: LocalHost, typed: "list[str]"
) -> None:
    class _Long(AppShell):
        launch = ": " + "z" * (_ceiling() - 1)
        prompt = re.compile(r"never> \Z")

    typed.clear()
    with pytest.raises(UnsupportedOnUserlandError, match=r"terminal=False"):
        async with _Long(host, timeout=5.0):
            pytest.fail("the launch must be refused")
    assert not any(_Long.launch in data for data in typed)


def _launch_of(length: int) -> str:
    """A launch line of *length* characters that prompts ``ok> `` and waits for a line."""
    tail = "; printf 'ok> '; read -r x"
    return ": " + "z" * (length - len(": ") - len(tail)) + tail


@pytest.mark.parametrize("framed", [True, False])
@pytest.mark.asyncio
async def test_a_launch_is_judged_as_typed_framed_or_bare(
    host: LocalHost, typed: "list[str]", framed: bool
) -> None:
    """At the most a line of it may be, the launch prompts; one more is refused, nothing typed.

    Bare (no frame brackets it) the most is the whole ceiling; framed, the
    frame's budget, which leaves room for its framing.
    """
    tty = await host.open_session("tty")
    inner = tty._session
    assert isinstance(inner, LocalSession)
    most = (
        typed_line_budget(inner._frame, echoes=inner.echoes, local_terminal=True)
        if framed
        else _ceiling()
    )
    typed.clear()
    with pytest.raises(UnsupportedOnUserlandError, match=r"terminal=False"):
        await tty._launch(
            _launch_of(most + 1), started=re.compile(r"ok> \Z"), framed=framed, timeout=10.0
        )
    assert typed == []
    prompted = await tty._launch(
        _launch_of(most), started=re.compile(r"ok> \Z"), framed=framed, timeout=10.0
    )
    assert isinstance(prompted, LaunchStarted)
    assert any(_launch_of(most) in data for data in typed)


@pytest.mark.asyncio
async def test_abandoning_a_session_whose_relay_has_exited_sweeps_nothing(
    host: LocalHost, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The shell's id may belong to another session by now: no ``KILL`` sweep of it."""
    tty = await host.open_session("tty")
    inner = tty._session
    assert isinstance(inner, LocalSession)
    assert inner._shell_pid is not None
    swept: list[int] = []
    monkeypatch.setattr(_pty_relay, "kill_session", swept.append)
    await tty.send("exit\n")
    await wait_for_async(
        inner._leader_exited.is_set, 10.0, interval=0.01, on_timeout="the relay never exited"
    )
    inner._abandon()
    assert swept == []


@pytest.mark.asyncio
async def test_abandoning_a_session_whose_relay_exited_unseen_by_the_loop_sweeps_nothing(
    host: LocalHost, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A relay that ended while no loop ran reads as running; the shell's parent says otherwise."""
    tty = await host.open_session("tty")
    inner = tty._session
    assert isinstance(inner, LocalSession)
    assert inner._pid is not None
    assert inner._shell_pid is not None
    swept: list[int] = []
    monkeypatch.setattr(_pty_relay, "kill_session", swept.append)
    os.kill(inner._pid, signal.SIGKILL)
    # Reaped here, or by asyncio's child-watcher thread, whose news only a
    # running loop would deliver: either way the loop has not learned it ended.
    with contextlib.suppress(ChildProcessError):
        os.waitpid(inner._pid, 0)  # noqa: ASYNC222 — blocking on purpose: the loop must not run
    relay = inner._process
    assert relay is not None
    try:
        assert relay.returncode is None
        assert not inner._leader_exited.is_set()
        inner._abandon()
        assert swept == []
    finally:
        _kill([inner._shell_pid])
        await _exit_delivered(relay)


@pytest.mark.asyncio
async def test_closing_runs_the_shell_s_exit_handler(host: LocalHost, tmp_path: Path) -> None:
    """After the hangup the shell is given what is left of the grace to run its ``EXIT`` trap."""
    marker = tmp_path / "exited"
    tty = await host.open_session("tty")
    await tty.run(f"trap 'sleep 0.3; echo ran > {marker}' EXIT")
    await tty.close()
    assert marker.read_text().strip() == "ran"


_ZOMBIE_LEFT_BEHIND = (
    "python3 -c 'import os, sys, time\n"
    "if os.fork() == 0:\n"
    "    if os.fork() == 0:\n"
    "        os._exit(0)\n"
    "    os.setsid()\n"
    '    open(sys.argv[1], "w").write(str(os.getpid()))\n'
    "    time.sleep(300)\n"
    "' {pid_file}"
)


@pytest.mark.asyncio
async def test_a_zombie_left_in_the_shell_s_session_does_not_hold_the_close(
    host: LocalHost, tmp_path: Path
) -> None:
    """A zombie whose parent left the session runs nothing: the grace does not wait for it."""
    pid_file = tmp_path / "parent"
    tty = await host.open_session("tty")
    await tty.run(_ZOMBIE_LEFT_BEHIND.format(pid_file=pid_file))
    parent = await _pid_in(pid_file)
    try:
        loop = asyncio.get_running_loop()
        began = loop.time()
        await tty.close()
        # Waiting for the zombie would spend the whole grace before the hangup;
        # a close that did not wait takes a small part of it, so a wide margin
        # holds on a loaded machine.
        assert loop.time() - began < _EXEC_REAP_TIMEOUT * 0.9
    finally:
        _kill([parent])


# A process whose main thread exits while another runs on: Linux shows it as a
# zombie (state Z) though it is alive. HUP and TERM are ignored, so only KILL ends it.
_MAIN_THREAD_EXITS = (
    "python3 -c 'import ctypes, os, signal, sys, threading, time\n"
    "signal.signal(signal.SIGHUP, signal.SIG_IGN)\n"
    "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
    "threading.Thread(target=time.sleep, args=(300,)).start()\n"
    'open(sys.argv[1], "w").write(str(os.getpid()))\n'
    "ctypes.CDLL(None).pthread_exit(None)\n"
    "' {pid_file} &"
)


def _threads_running(pid: int) -> bool:
    """Whether any thread of *pid* runs; its state alone says Z once its main thread exited."""
    # The listing itself answers whether the process is there: one that is reaped
    # between a check and the listing would fail the listing.
    try:
        tasks = list(Path(f"/proc/{pid}/task").iterdir())
    except OSError:
        return _running(pid) if not Path("/proc").is_dir() else False
    for task in tasks:
        with contextlib.suppress(OSError):
            stat = (task / "stat").read_text()
            if stat[stat.rfind(")") + 2] != "Z":
                return True
    return False


@pytest.mark.asyncio
async def test_closing_kills_a_process_whose_main_thread_exited_while_another_runs(
    host: LocalHost, tmp_path: Path, short_grace: None
) -> None:
    """Shown as a zombie, such a process still runs: the close signals it as any other."""
    pid_file = tmp_path / "pid"
    tty = await host.open_session("tty")
    await tty.run(_MAIN_THREAD_EXITS.format(pid_file=pid_file))
    pid = await _pid_in(pid_file)
    try:
        await tty.close()
        await wait_for_async(
            lambda: not _threads_running(pid),
            10.0,
            interval=0.01,
            on_timeout=f"the process whose main thread exited ({pid}) still runs",
        )
    finally:
        _kill([pid])


def _interpreter(tmp_path: Path, body: str) -> str:
    """An executable standing in for the interpreter that runs the relay."""
    script = tmp_path / "python"
    script.write_text(f"#!/bin/sh\n{body}\n")
    script.chmod(0o755)
    return str(script)


@pytest.mark.asyncio
async def test_a_relay_that_never_prints_its_pid_fails_the_open_within_the_deadline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid_file = tmp_path / "pid"
    monkeypatch.setattr(
        sys, "executable", _interpreter(tmp_path, f"echo $$ > {pid_file}; exec sleep 300")
    )
    session = LocalSession(terminal=True)
    session._init_timeout = 0.5
    try:
        with pytest.raises(ConnectionError, match=r"pid"):
            await asyncio.wait_for(session._ensure_initialized(), 10.0)
        await _gone(await _pid_in(pid_file), "the relay that never printed")
    finally:
        await session.close()
        if pid_file.exists():
            _kill([int(pid_file.read_text())])


@pytest.mark.asyncio
async def test_text_before_the_relay_s_pid_line_is_not_taken_for_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An interpreter's startup warning (stderr is merged) comes first; the pid is still read."""
    real = sys.executable
    monkeypatch.setattr(
        sys,
        "executable",
        _interpreter(tmp_path, f'echo "Warning: 12345"; echo 4242; exec {real} "$@"'),
    )
    session = LocalSession(terminal=True)
    try:
        await session._ensure_initialized()
        shell = (await session.run_cmd(cmd="echo $$")).output
        assert session._shell_pid == int(shell)
    finally:
        await session.close()


@pytest.mark.parametrize("secret", [False, True])
@pytest.mark.asyncio
async def test_an_expects_answer_too_long_for_a_local_terminal_is_refused_before_anything_is_typed(
    host: LocalHost, typed: "list[str]", secret: bool
) -> None:
    """An application line's answer is judged as a ``run``'s is; a secret is never shown."""
    async with _Py(host, timeout=10.0) as py:
        typed.clear()
        answer = "q" * (_ceiling() + 1)
        with pytest.raises(UnsupportedOnUserlandError, match=r"terminal=False") as refused:
            await py.cmd(
                "input()",
                expects=(r"never", SecretStr(answer) if secret else answer + "\n"),
            )
        assert typed == []
        assert answer not in str(refused.value)
        assert (await py.cmd("1 + 1")).output == "2"
