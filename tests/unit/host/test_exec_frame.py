"""The exec frame: a shell-routed ``exec`` runs in a subshell of its own (#935).

What it promises, each against the real shells of the matrix on a pty
(:mod:`tests.unit.host._pty_session`): nothing the command changes reaches
the next command; an inherited ``set -e`` still stops it at its first
failure and its own status comes back; its stdin is at end of file; a
timed-out ``exec`` gives the shell back its ``set -e``. And the pieces that
make those hold: the end record and its parser, the status rule above 255,
the one body rule both frames apply, the isolation a frame's class carries,
the registration rule that keeps an exec frame readable, the measured
payloads, and the test side's one reader of both frame shapes.

No module-level asyncio mark: this module mixes sync and async tests, and a
module mark on a sync test is a warning, which is an error here.
"""

import asyncio
import hashlib
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from otto.host.command_frame import (
    AshFrame,
    BashFrame,
    CommandFrame,
    ExecInput,
    ExecRestore,
    RawFrame,
    SessionMarkers,
    ZephyrFrame,
    ZephyrSerialFrame,
    _check_frame_class,
    _launch_is_bracketed,
)
from otto.host.element import Element
from otto.host.embedded_host import EmbeddedHost
from otto.host.exit_status import subshell_status_of
from otto.host.output_codec import PatternReader
from otto.host.terminal_mapping import establish_exec_state
from otto.logger.mode import LogMode
from tests._fixtures import exec_frame_payloads
from tests._fixtures.fake_shell import end_record, parse_bash_frame
from tests._fixtures.interactive_shell import RC_EDITING
from tests._fixtures.paths import ensure_custom_hosts_on_path
from tests.conformance._vocabulary import POSIX
from tests.unit.host._pty_session import (
    PTY_SHELLS,
    PtySession,
    pty_session,
    reads_bang_and_hash_as_a_script_does,
)
from tests.unit.host._session_feed import scripted_shell, scripted_shell_unopened
from tests.unit.host.test_frame_shell_portability import FRAME_EDGE_CASES
from tests.unit.host.test_session_exec_pooled import _exec, _mgr

# As tests/unit/host/test_shell_transcripts.py imports it: the package's own
# name, which the registry already knows.
ensure_custom_hosts_on_path()
from custom_hosts.zephyr_inline import ZephyrInlineRetcodeFrame

ANY_VALUE = object()
READ = POSIX.state_read_command
M = SessionMarkers.for_session(session_id="0" * 8)


def embedded_host_over(session):
    """An :class:`EmbeddedHost` whose default session is *session* (alive)."""
    host = EmbeddedHost(
        ip="192.0.2.1",
        element=Element(name="zephyr37_fat"),
        log=LogMode.QUIET,
        command_frame=ZephyrFrame(),
    )
    host._live_session_mgr()._session = session
    return host


@pytest.mark.parametrize("name", PTY_SHELLS)
@pytest.mark.parametrize("setup", ["", "set -e", "set -eu"])
@pytest.mark.asyncio
async def test_state_set_in_one_exec_does_not_reach_the_next(name, setup):
    assert POSIX.exec_state_set_command is not None
    assert POSIX.exit_session_command is not None
    assert READ is not None
    async with pty_session(name, setup=setup) as s:
        before = (await s.exec_(READ)).output
        await s.exec_(POSIX.exec_state_set_command)
        await s.exec_(POSIX.exit_session_command)
        after = (await s.exec_(READ)).output
    assert after == before


@pytest.mark.parametrize("name", PTY_SHELLS)
@pytest.mark.parametrize("setup", ["", "set -e", "set -eu"])
@pytest.mark.parametrize(
    ("cmd", "value", "code"),
    [
        ("false; printf continued", None, None),  # value and code depend on setup (M2)
        ("exit 7", "", 7),
        ("sh -c 'kill -TERM $$'", ANY_VALUE, 143),  # a pty may show the shell's `Terminated`
        ("exec sh -c 'kill -TERM $$'", ANY_VALUE, 143),
        ("f() { return 271; }; f", "", 15),  # M1: truncated in the subshell
    ],
)
@pytest.mark.asyncio
async def test_the_end_marker_always_arrives_with_the_command_s_own_semantics(
    name, setup, cmd, value, code
):
    async with pty_session(name, setup=setup) as s:
        r = await s.exec_(cmd, timeout=5)
        if value is None:
            value, code = ("", 1) if "e" in setup else ("continued", 0)
        assert (r.timed_out, r.retcode) == (False, code)
        assert s.alive
        if value is not ANY_VALUE:
            assert r.output == value
        assert (await s.exec_("printf '%s\\n' ok")).output == "ok"


@pytest.mark.parametrize("name", PTY_SHELLS)
@pytest.mark.parametrize("setup", ["set -e", "set -eu"])
@pytest.mark.asyncio
async def test_a_timed_out_exec_gives_the_parent_back_its_errexit(name, setup):
    async with pty_session(name, setup=setup) as s:
        assert (await s.exec_("exec sleep 30", timeout=0.3)).timed_out
        assert not s._needs_recovery
        assert s.alive
        opts = (await s.run_cmd(cmd="echo $-")).output
        nxt = await s.exec_("false; printf continued", timeout=5)
    assert "e" in opts
    assert ("u" in opts) == ("u" in setup)
    assert (nxt.output, nxt.retcode) == ("", 1)


@pytest.mark.asyncio
async def test_control_without_the_post_recovery_line_the_parent_keeps_set_plus_e(monkeypatch):
    async def _no_restore(self, restore):  # restores nothing, reports success
        return None

    monkeypatch.setattr(PtySession, "_restore_after_interrupt", _no_restore)
    async with pty_session("dash" if "dash" in PTY_SHELLS else "sh", setup="set -e") as s:
        await s.exec_("exec sleep 30", timeout=0.3)
        assert s.alive
        assert "e" not in (await s.run_cmd(cmd="echo $-")).output


_CANCEL_SHELLS = [n for n in ("bash", "dash", "busybox-sh") if n in PTY_SHELLS]
"""The shells a cancelled exec's recovery is pinned on.

Each skips the frame's tail when a ``^C`` ends a user's command, so what the
tail puts back is recovery's to restore."""

ARMED = "armed"
"""What the cancelled exec prints once its terminal change is made."""


def test_the_cancel_pins_have_a_shell_to_run_on():
    assert _CANCEL_SHELLS, "none of bash, dash, busybox sh is installed: the pins run nowhere"


async def _cancel_once_armed(run_one, cmd):
    """Start *run_one(cmd, on_output)*, cancel it once the command printed :data:`ARMED`."""
    armed = asyncio.Event()

    def sink(line: str) -> None:
        if ARMED in line:
            armed.set()

    task = asyncio.ensure_future(run_one(cmd, sink))
    await asyncio.wait_for(armed.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


_DAMAGE = f"{POSIX.terminal_change_command}; echo arm''ed; sleep 30"
"""An exec that changes the terminal, prints :data:`ARMED` (a word its own text does not
carry, so an echo of the typed line cannot match), then blocks until it is interrupted."""


class _WatchedPty(PtySession):
    """A :class:`PtySession` that sets :attr:`armed` once a read returns :data:`ARMED`."""

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.armed = asyncio.Event()

    async def read_transport_until(self, *, pattern: re.Pattern[str]) -> str:
        data = await super().read_transport_until(pattern=pattern)
        if ARMED in data:
            self.armed.set()
        return data


@pytest.mark.parametrize("name", _CANCEL_SHELLS)
@pytest.mark.asyncio
async def test_a_cancelled_exec_gives_the_parent_back_its_errexit_and_terminal(name):
    async with pty_session(name, setup="set -e") as s:
        await _cancel_once_armed(
            lambda cmd, sink: s.exec_(cmd, timeout=40, on_output=sink), _DAMAGE
        )
        opts = (await s.run_cmd(cmd="echo $-", timeout=10)).output
        terminal = (await s.run_cmd(cmd=POSIX.terminal_read_command, timeout=10)).output
        nxt = await s.exec_("false; echo reached", timeout=10)
        assert s.alive
    assert "e" in opts
    assert terminal == POSIX.terminal_baseline_answer
    assert (nxt.output, nxt.retcode) == ("", 1)


@pytest.mark.parametrize("name", _CANCEL_SHELLS)
@pytest.mark.asyncio
async def test_a_pooled_session_cancelled_mid_exec_is_closed_not_handed_out(name):
    """A cancelled pooled exec closes its session: the next exec is on a fresh one."""
    mgr = _mgr()
    made: list[_WatchedPty] = []

    def factory():
        made.append(_WatchedPty(name))
        return made[-1]

    mgr._session_factory = factory
    exec_input = ExecInput(stdin_eof=True, restore=ExecRestore.BASELINE)

    def pooled(cmd):
        return _exec(mgr, cmd=cmd, timeout=40, exec_input=exec_input)

    try:
        assert (await pooled("true")).retcode == 0
        (session,) = made
        assert (await session.run_cmd(cmd="set -e", timeout=5)).retcode == 0
        task = asyncio.ensure_future(pooled(_DAMAGE))
        await asyncio.wait_for(session.armed.wait(), 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not session.alive
        terminal = await pooled(POSIX.terminal_read_command)
        nxt = await pooled("false; echo reached")
        assert len(made) == 2
        assert made[0] is session
    finally:
        for s in made:
            await s.close()
    assert terminal.output == POSIX.terminal_baseline_answer
    assert (nxt.output, nxt.retcode) == ("reached", 0), "a fresh session has no set -e"


class _RecordingPty(_WatchedPty):
    """A :class:`_WatchedPty` that records what is written to it."""

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.writes: list[str] = []

    async def write_transport(self, *, data) -> None:
        self.writes.append(str(data))
        await super().write_transport(data=data)


def _pooled_mgr(name):
    mgr = _mgr()
    made: list[_RecordingPty] = []

    def factory():
        made.append(_RecordingPty(name))
        return made[-1]

    mgr._session_factory = factory
    return mgr, made


def _idle_names(mgr) -> list[str]:
    return [s.name for idle in mgr._exec_pools.values() for s in idle]


_PARTIAL = "otto-part''ial"
"""What the stopped exec prints before it blocks (its typed text does not carry the word)."""


async def _stop_pooled(mgr, made, how):
    """Run one exec on the pooled session, stop the next by *how*, and return what is known."""
    exec_input = ExecInput(stdin_eof=True, restore=ExecRestore.BASELINE)
    first = await _exec(mgr, cmd="true", exec_input=exec_input)
    assert first.retcode == 0
    (kept,) = _idle_names(mgr)
    (session,) = made
    cmd = f"echo {_PARTIAL}; echo arm''ed; sleep 30"
    written = len(session.writes)
    result = None
    if how == "timeout":
        result = await _exec(mgr, cmd=cmd, timeout=3, exec_input=exec_input)
        assert session.armed.is_set(), "the command never started within its budget"
    else:
        task = asyncio.ensure_future(_exec(mgr, cmd=cmd, timeout=40, exec_input=exec_input))
        await asyncio.wait_for(session.armed.wait(), 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    after = session.writes[written:]
    return kept, session, result, after


@pytest.mark.parametrize("how", ["timeout", "cancel"])
@pytest.mark.parametrize("name", _CANCEL_SHELLS)
@pytest.mark.asyncio
async def test_a_stopped_pooled_exec_closes_its_terminal_session_probed_not_restored(name, how):
    """Interrupted and probed, never restored: the session is closed, the next exec gets another."""
    mgr, made = _pooled_mgr(name)
    try:
        kept, session, result, after = await _stop_pooled(mgr, made, how)
        # The command's own line, the interrupt, then the recovery probe that
        # confirms the command is gone; no restore line.
        assert after[1] == "\x03", after
        assert len(after) > 2, "no recovery probe after the ^C"
        restore_line = session._frame.restore_line(ExecRestore.BASELINE, session._markers)
        assert restore_line is not None
        assert restore_line not in after, after
        assert not session.alive
        assert kept not in _idle_names(mgr)
        nxt = await _exec(
            mgr,
            cmd="echo again",
            exec_input=ExecInput(stdin_eof=True),
        )
        assert nxt.output == "again"
        (fresh,) = _idle_names(mgr)
        assert fresh != kept
        assert len(made) == 2
    finally:
        for s in made:
            await s.close()
    if result is not None:
        assert result.timed_out
        assert "otto-partial" in result.output


def _running(pid: int) -> bool:
    """Whether *pid* is a process that has not exited (a zombie has)."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
        return stat.rsplit(")", 1)[1].split()[0] != "Z"
    except (FileNotFoundError, ProcessLookupError):  # gone, or reaped between open and read
        return False


_SIGNAL_MASKS = ("SigPnd", "ShdPnd", "SigBlk", "SigIgn", "SigCgt")
"""The ``/proc/<pid>/status`` masks that say whether an interrupt is pending, blocked or ignored."""


def _describe(pid: int) -> "tuple[str, int] | None":
    """*pid* as ``/proc`` shows it, and its parent pid, or ``None`` once it is gone.

    The name and state; its process group, session and terminal foreground
    group (``fg``: a ^C reaches the process only when ``fg`` is its group);
    and its pending, blocked, ignored and caught signal masks.
    """
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
        status = Path(f"/proc/{pid}/status").read_text()
    except (FileNotFoundError, ProcessLookupError):
        return None
    name = stat[stat.index("(") : stat.rindex(")") + 1]
    state, ppid, pgrp, sid, _tty, tpgid = stat.rsplit(")", 1)[1].split()[:6]
    masks = dict(
        line.split(":\t", 1) for line in status.splitlines() if line.startswith(_SIGNAL_MASKS)
    )
    signals = " ".join(f"{key}={masks.get(key, '?')}" for key in _SIGNAL_MASKS)
    return f"{pid} {name} {state} pgrp={pgrp} sid={sid} fg={tpgid} {signals}", int(ppid)


def _chain(pid: int) -> str:
    """*pid* and up to four of its parents, each as :func:`_describe` shows it."""
    links = []
    at = pid
    for _ in range(5):
        described = _describe(at)
        if described is None:
            links.append(f"{at} gone")
            break
        line, at = described
        links.append(line)
        if at == 0:
            break
    return " <- ".join(links)


async def _outlived_report(pid: int) -> str:
    """What is known of a stopped command's *pid* still running, and of how it ended.

    Read after the fact, so it cannot change the verdict: the caller has
    already seen the process running. It records the process and its parents
    (:func:`_chain`), then polls for up to two seconds: a process that ends
    says how soon, one that does not is described again at the end (#1717).
    """
    first = _chain(pid)
    loop = asyncio.get_running_loop()
    began = loop.time()
    while _running(pid) and loop.time() - began < 2:  # noqa: ASYNC110 — another process's exit sets no event
        await asyncio.sleep(0.005)
    if not _running(pid):
        return f"{first}; ended {loop.time() - began:.3f} s later"
    return f"{first}; still running after 2 s: {_chain(pid)}"


@pytest.mark.asyncio
async def test_the_outlived_report_names_the_process_its_parents_and_its_end():
    """The diagnostic a failed stop prints: a process that ends a moment later says so."""
    proc = await asyncio.create_subprocess_exec("sleep", "30")
    kill = asyncio.get_running_loop().call_later(0.2, proc.kill)
    try:
        report = await _outlived_report(proc.pid)
    finally:
        kill.cancel()
        if proc.returncode is None:
            proc.kill()
        await proc.wait()
    assert report.startswith(f"{proc.pid} (sleep) "), report
    assert f" <- {os.getpid()} " in report, report
    assert re.search(r"pgrp=\d+ sid=\d+ fg=-?\d+ SigPnd=\w+ ShdPnd=\w+ SigBlk=\w+", report), report
    assert re.search(r"; ended \d+\.\d{3} s later$", report), report


@pytest.mark.asyncio
async def test_the_outlived_report_of_a_process_already_gone_says_so():
    """A process that exited before the report is read is named gone, not described."""
    proc = await asyncio.create_subprocess_exec("true")
    await proc.wait()
    report = await _outlived_report(proc.pid)
    assert re.fullmatch(rf"{proc.pid} gone; ended \d+\.\d{{3}} s later", report), report


class _ClosingWitness(_RecordingPty):
    """A :class:`_RecordingPty` that notes, as its close starts, whether *pid_file*'s process runs.

    This double's close kills the pty's foreground group, which a real
    transport's close (an ssh channel's) does not: the witness is taken before
    it, so only the stop that ran before the close can have ended the command.
    """

    def __init__(self, name: str, pid_file) -> None:
        super().__init__(name)
        self.pid_file = pid_file
        self.running_at_close: bool | None = None

    async def close(self) -> None:
        if self.running_at_close is None and self.pid_file.exists():
            self.running_at_close = _running(int(self.pid_file.read_text()))
        await super().close()


def _long_running(start, *, trap: bool) -> str:
    """A command that writes its pid to *start*, prints :data:`ARMED`, and runs until stopped.

    With *trap* its INT trap sleeps first, so it dies a moment after the
    interrupt and only a stop that waits for the shell to come back sees it
    gone. Without, it dies on the interrupt.
    """
    handler = 'trap "sleep 1; exit 0" INT; ' if trap else ""
    return f"sh -c '{handler}echo $$ > {start}; echo arm\"\"ed; while :; do sleep 0.1; done'"


_STOPPED = [
    pytest.param(False, False, id="plain"),
    pytest.param(False, True, id="plain-owned"),
    pytest.param(True, False, id="int-trap"),
    pytest.param(True, True, id="int-trap-owned"),
]
"""``(trap, owned)``: what every shell stops cleanly, on either session shape.

On dash and BusyBox sh an owned command's parent is the own-command
wrapper's subshell, not the shell; the wrapper's INT trap
(:data:`~otto.host.command_frame.OWN_INT_TRAP`) keeps that subshell until
the command is gone, so the stop still waits for it."""


async def _stop_pooled_witnessed(name, start, *, trap: bool, owned: bool) -> None:
    """Time out one pooled exec of :func:`_long_running`; its command is gone by the close."""
    mgr = _mgr()
    made: list[_ClosingWitness] = []

    def factory():
        made.append(_ClosingWitness(name, start))
        return made[-1]

    mgr._session_factory = factory
    try:
        result = await _exec(
            mgr,
            cmd=_long_running(start, trap=trap),
            timeout=3,
            exec_input=ExecInput(stdin_eof=True, restore=ExecRestore.BASELINE),
            owned=owned,
        )
        assert result.timed_out
        (session,) = made
        assert session.armed.is_set(), "the command never started within its budget"
        assert not session.alive
        assert session.running_at_close is False, (
            f"the session was closed while its command still ran: {session.running_at_close}"
        )
    finally:
        for s in made:
            await s.close()


async def _stop_on_the_shared_terminal(name, start, *, trap: bool, owned: bool) -> None:
    """Time out one exec of :func:`_long_running` on the default session; gone before the next.

    The shared terminal (run's own session, a console's) is recovered, not
    closed, so the stopped command must be gone before the next command is
    typed, and that command must answer.
    """
    mgr = _mgr()
    made: list[_RecordingPty] = []

    def factory():
        made.append(_RecordingPty(name))
        return made[-1]

    mgr._session_factory = factory
    try:
        result = await mgr.run_cmd(
            cmd=_long_running(start, trap=trap),
            timeout=3,
            exec_input=ExecInput(stdin_eof=True, restore=ExecRestore.START),
            **({"owned": True} if owned else {}),
        )
        assert result.timed_out
        (session,) = made
        assert session.armed.is_set(), "the command never started within its budget"
        pid = int(start.read_text())
        if _running(pid):
            report = await _outlived_report(pid)
            pytest.fail(
                f"the command outlived its stop: {report}; otto last wrote "
                f"{session.writes[-4:]!r}; output {result.output!r}"
            )
        nxt = await mgr.run_cmd(cmd="echo again", timeout=5)
        assert (nxt.timed_out, nxt.output, nxt.retcode) == (False, "again", 0)
        assert made == [session], "the shared terminal was recovered, not replaced"
    finally:
        for s in made:
            await s.close()


@pytest.mark.parametrize(("trap", "owned"), _STOPPED)
@pytest.mark.parametrize("name", _CANCEL_SHELLS)
@pytest.mark.asyncio
async def test_a_timed_out_pooled_exec_returns_once_its_command_is_gone(
    name, trap, owned, tmp_path
):
    """By the time the pool closes the stopped session, the process its command started has exited.

    An INT-trapping command takes a moment to die on the interrupt, so only a
    stop that waits for the shell to come back sees it gone. An *owned*
    command is typed one subshell deeper (the own-command wrapper); the
    interrupt still reaches it, and the wrapper waits for it.
    """
    await _stop_pooled_witnessed(name, tmp_path / "pid", trap=trap, owned=owned)


@pytest.mark.parametrize(("trap", "owned"), _STOPPED)
@pytest.mark.parametrize("name", _CANCEL_SHELLS)
@pytest.mark.asyncio
async def test_a_timed_out_exec_on_the_shared_terminal_is_gone_before_the_next(
    name, trap, owned, tmp_path
):
    """The shared terminal's shape (``ExecRestore.START``): recovered, its command gone first."""
    await _stop_on_the_shared_terminal(name, tmp_path / "pid", trap=trap, owned=owned)


@pytest.mark.parametrize("name", PTY_SHELLS)
@pytest.mark.asyncio
async def test_nothing_after_the_interrupted_part_of_an_owned_run_runs(name, tmp_path):
    """The wrapper exits once its foreground command has ended, and the session goes on."""
    resumed = tmp_path / "resumed"
    async with pty_session(name) as s:
        stopped = await s.run_cmd(
            cmd=f"echo arm''ed; /bin/sleep 30; echo > {resumed}", timeout=2, owned=True
        )
        assert stopped.timed_out
        assert "armed" in stopped.output
        nxt = await s.run_cmd(cmd="echo again", timeout=10)
        assert s.alive
    assert nxt.output == "again"
    assert not resumed.exists(), "the rest of the stopped command ran"


@pytest.mark.parametrize("exec_", [False, True], ids=["run", "exec"])
@pytest.mark.parametrize("name", [n for n in _CANCEL_SHELLS if n != "bash"])
@pytest.mark.asyncio
async def test_an_owned_command_interrupted_by_its_caller_is_not_a_success(name, exec_):
    """A caller's expect answers with ``^C``: where the wrapper traps it, the status says so."""
    exec_input = ExecInput(stdin_eof=False, restore=ExecRestore.BASELINE) if exec_ else None
    async with pty_session(name) as s:
        r = await s.run_cmd(
            # One child prints it and becomes the sleep. The wrapper is then waiting
            # for that child, and the child starts no other: dash loses an
            # interrupt that arrives while it starts one.
            cmd="sh -c 'echo arm\"\"ed; exec sleep 30'; echo resumed",
            expects=[("armed", "\x03")],
            timeout=10,
            exec_input=exec_input,
            owned=True,
        )
    assert (r.status.is_ok, r.retcode) == (False, 130), r


@pytest.mark.parametrize("how", ["timeout", "cancel"])
@pytest.mark.asyncio
async def test_a_stopped_exec_on_a_session_of_its_own_is_still_recovered(how):
    """Off the pool (a default session's exec), the stop still probes and restores."""
    name = _CANCEL_SHELLS[0]
    s = _RecordingPty(name)
    try:
        await s._ensure_initialized()
        written = len(s.writes)
        if how == "timeout":
            r = await s.exec_("echo arm''ed; sleep 30", timeout=3)
            assert r.timed_out
        else:
            await _cancel_once_armed(
                lambda cmd, sink: s.exec_(cmd, timeout=40, on_output=sink),
                "echo arm''ed; sleep 30",
            )
        assert len(s.writes[written:]) > 2, "recovered: a probe and a restore after the ^C"
        assert s.alive
        assert (await s.exec_("echo again", timeout=10)).output == "again"
    finally:
        await s.close()


class _UnconfirmedRestore(_WatchedPty):
    """A :class:`_WatchedPty` whose restore line gets no confirmation, and that records writes."""

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.writes: list[str] = []
        self.refuse_restore = False

    async def write_transport(self, *, data) -> None:
        self.writes.append(str(data))
        await super().write_transport(data=data)

    async def read_transport_until(self, *, pattern: re.Pattern[str]) -> str:
        # The restore line is typed, and its confirmation is waited for under the
        # product's own bound on text the shell never prints: a missing reply.
        if self.refuse_restore and pattern == self._frame.restored_pattern(self._markers):
            pattern = re.compile("otto-never-said")
        return await super().read_transport_until(pattern=pattern)


@pytest.mark.parametrize("name", _CANCEL_SHELLS)
@pytest.mark.asyncio
async def test_a_session_whose_restore_is_not_confirmed_gets_no_next_command(name):
    s = _UnconfirmedRestore(name)
    try:
        await s._ensure_initialized()
        task = asyncio.ensure_future(s.exec_(_DAMAGE, timeout=40))
        await asyncio.wait_for(s.armed.wait(), 5)
        s.refuse_restore = True
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        before = len(s.writes)
        with pytest.raises(RuntimeError, match="session is not alive"):
            await s.exec_("echo otto-next-command", timeout=5)
        assert not s.alive
        assert not any("otto-next-command" in w for w in s.writes[before:]), s.writes[before:]
    finally:
        await s.close()


@pytest.mark.parametrize("name", PTY_SHELLS)
@pytest.mark.parametrize("restore", list(ExecRestore))
@pytest.mark.asyncio
async def test_an_exec_that_never_starts_restores_no_earlier_exec_s_errexit(name, restore):
    async with pty_session(name, restore=restore) as s:
        await s.run_cmd(cmd="set -e")
        assert (await s.exec_("true")).retcode == 0
        await s.run_cmd(cmd="set +e")
        assert (await s.exec_("true", timeout=0)).timed_out
        opts = (await s.run_cmd(cmd="echo $-")).output
        nxt = await s.exec_("false; printf continued", timeout=5)
        assert s.alive
    assert "e" not in opts
    assert (nxt.output, nxt.retcode) == ("continued", 0)


@pytest.mark.parametrize(
    ("reported", "expected"), [(0, 0), (7, 7), (143, 143), (255, 255), (271, 143), (265, 137)]
)
def test_the_exec_status_canonicalises_only_above_255(reported, expected):
    assert subshell_status_of(reported) == expected
    assert BashFrame().extract_exec_retcode(end_record(M, reported, flag="B"), m=M) == expected


def test_a_missing_end_is_still_minus_one():
    assert BashFrame().extract_exec_retcode("no marker", m=M) == -1


@pytest.mark.skipif(
    shutil.which("ksh") is None, reason="ksh is optional, as in test_frame_shell_portability"
)
def test_a_ksh_signal_death_in_the_exec_frame_parses_as_143():
    payload = BashFrame().frame_exec(
        "exec sh -c 'kill -TERM $$'", m=M, stdin_eof=True, restore=ExecRestore.BASELINE
    )
    out = subprocess.run(["ksh"], input=payload, capture_output=True, text=True, check=False).stdout
    assert BashFrame().extract_exec_retcode(out, m=M) == 143
    assert BashFrame().extract_retcode(out, m=M) == 271


@pytest.mark.parametrize("case", FRAME_EDGE_CASES)
@pytest.mark.parametrize("name", PTY_SHELLS)
@pytest.mark.asyncio
async def test_frame_exec_keeps_every_frame_edge_case(case, name):
    async with pty_session(name) as s:
        r = await s.exec_(case.text, timeout=5)
    assert (r.timed_out, r.output, r.retcode) == (False, case.expected, case.code)


@pytest.mark.parametrize("name", PTY_SHELLS)
@pytest.mark.asyncio
async def test_an_exec_reads_end_of_file_and_a_run_keeps_the_terminal(name):
    assert POSIX.stdin_eof_command is not None
    async with pty_session(name) as s:
        r = await s.exec_(POSIX.stdin_eof_command, timeout=5)
        assert (r.timed_out, r.output) == (False, "otto-cf-eof")
        t = await s.run_cmd(cmd="[ -t 0 ] && echo tty", timeout=5)
        assert t.output == "tty"


def test_frame_and_frame_exec_share_one_body_rule():
    for cmd in ["", "# only a comment", "x \\", "a\nb"]:
        body = BashFrame._frame_body(cmd)
        assert body in BashFrame().frame(cmd, m=M)
        assert body in BashFrame().frame_exec(
            cmd, m=M, stdin_eof=True, restore=ExecRestore.BASELINE
        )


def test_isolation_is_derived_from_the_frame_exec_a_frame_has():
    assert BashFrame().isolates_exec
    assert AshFrame().isolates_exec
    for frame in (ZephyrFrame(), ZephyrSerialFrame(), ZephyrInlineRetcodeFrame()):
        assert not frame.isolates_exec
        assert frame.frame_exec(
            "c", m=M, stdin_eof=True, restore=ExecRestore.BASELINE
        ) == frame.frame("c", m=M)

    class DirectBash(BashFrame):
        type_name = "direct-bash"

    class BelowAsh(AshFrame):
        type_name = "below-ash"

    class OwnZephyr(ZephyrFrame):
        type_name = "own-zephyr"

    class Delegating(ZephyrFrame):
        """Overrides frame_exec only to delegate to frame: the author's error the docs name."""

        type_name = "delegating"

        def frame_exec(self, cmd, *, m, stdin_eof, restore):
            return self.frame(cmd, m=m)

    assert DirectBash().isolates_exec
    assert BelowAsh().isolates_exec
    assert not OwnZephyr().isolates_exec
    assert Delegating().isolates_exec  # the derivation reads the override, not the payload


def test_a_frame_that_re_spells_frame_below_frame_exec_is_refused():
    class Own(BashFrame):
        type_name = "own-bash"

        def frame(self, cmd, *, m):
            return f"{m.begin}\n{cmd}\n{m.end_prefix}\n"

    with pytest.raises(TypeError, match="frame_exec"):
        _check_frame_class("own-bash", Own)


def test_a_frame_that_re_spells_end_pattern_below_frame_exec_is_refused():
    class Own(AshFrame):
        type_name = "own-ash"

        def end_pattern(self, m):
            return re.compile(re.escape(m.end_prefix))

    with pytest.raises(TypeError, match="frame_exec"):
        _check_frame_class("own-ash", Own)


def test_an_isolating_frame_without_the_restore_protocol_is_refused():
    class NoRestore(ZephyrFrame):
        type_name = "no-restore"

        def frame_exec(self, cmd, *, m, stdin_eof, restore):
            return self.frame(cmd, m=m)

    with pytest.raises(TypeError, match="restore_line"):
        _check_frame_class("no-restore", NoRestore)


def test_every_frame_otto_and_its_examples_register_passes_the_exec_frame_check():
    for frame in (BashFrame, AshFrame, ZephyrFrame, ZephyrSerialFrame, ZephyrInlineRetcodeFrame):
        _check_frame_class(frame.type_name, frame)


def test_the_base_exec_status_is_the_run_status():
    out = f"{M.begin}\r\nx\r\nretval\r\n0\r\n{M.end_prefix}"
    assert ZephyrFrame().extract_exec_retcode(out, m=M) == ZephyrFrame().extract_retcode(out, m=M)


@pytest.mark.asyncio
async def test_an_embedded_exec_renders_run_s_frame_and_parses_its_status():
    s = await scripted_shell(frame=ZephyrFrame(), replies={"kernel version": ("Zephyr 3.7", 0)})
    host = embedded_host_over(s)
    r = await host.exec("kernel version")
    assert s.written_frames[-1] == ZephyrFrame().frame("kernel version", m=s.markers)
    assert (r.output, r.retcode) == ("Zephyr 3.7", 0)


@pytest.mark.asyncio
async def test_a_pooled_exec_reaches_the_session_with_one_exec_input():
    mgr = _mgr()
    made = []

    def factory():
        made.append(scripted_shell_unopened(replies={"true": ("", 0)}))
        return made[-1]

    mgr._session_factory = factory
    r = await _exec(mgr, cmd="true", exec_input=ExecInput(stdin_eof=True))
    assert (r.timed_out, r.retcode) == (False, 0)
    framed = next(
        f for f in map(parse_bash_frame, made[-1].written_frames) if f and f.cmd == "true"
    )
    assert framed.isolated
    assert framed.stdin_eof
    assert framed.cmd == "true"


_MEASURED_COMMANDS = [
    "c",
    "echo 'it'\\''s' \"$HOME\" '$x'",
    "printf a\nprintf b",
    "cat <<'EOF'\n$x 'q'\nEOF",
    "# only a comment",
    "",
    "echo a \\",
]
"""Commands whose quotes, newlines, ``$``, here-doc and ends both renderers must agree on."""


@pytest.mark.parametrize("cmd", _MEASURED_COMMANDS)
def test_the_measured_payloads_are_the_product_frames(cmd):
    assert M.restored == exec_frame_payloads.restored_marker(M)
    for restore, var in ((ExecRestore.BASELINE, "__otto_base"), (ExecRestore.START, "__otto_tty")):
        assert BashFrame().terminal_restore(restore) == exec_frame_payloads.terminal_restore(var)
        assert BashFrame().errexit_restore() == exec_frame_payloads.errexit_restore()
        assert BashFrame().restore_line(restore, M) == exec_frame_payloads.restore_line(var, M)
        for eof in (True, False):
            for credential in (True, False):
                expected = exec_frame_payloads.shape_c(
                    cmd,
                    m=M,
                    stdin_eof=eof,
                    start_var=var if restore is ExecRestore.START else None,
                    credential=credential,
                )
                assert (
                    BashFrame().frame_exec(
                        cmd, m=M, stdin_eof=eof, restore=restore, credential=credential
                    )
                    == expected
                )


def test_each_restore_half_appears_verbatim_in_both_compositions():
    frame = BashFrame()
    for restore in ExecRestore:
        line = frame.restore_line(restore, M)
        payload = frame.frame_exec("c", m=M, stdin_eof=True, restore=restore)
        assert line is not None
        for half in (frame.terminal_restore(restore), frame.errexit_restore()):
            assert half in line
            assert half in payload


def test_the_test_side_frame_reader_reads_both_shapes():
    shapes = [(BashFrame().frame("c", m=M), False, False, False)]
    shapes += [
        (
            BashFrame().frame_exec("c", m=M, stdin_eof=e, restore=r, credential=k),
            True,
            e,
            k,
        )
        for e in (True, False)
        for r in ExecRestore
        for k in (True, False)
    ]
    for payload, isolated, eof, credential in shapes:
        f = parse_bash_frame(payload)
        assert f is not None
        assert (f.cmd, f.isolated, f.stdin_eof, f.credential) == ("c", isolated, eof, credential)


@pytest.mark.parametrize("flag", ["", "B", "N"])
@pytest.mark.asyncio
async def test_each_end_record_completes_one_read_split_at_every_offset(flag):
    """A record split anywhere ends the read once, with the exact output, status and flag."""
    frame = BashFrame()
    pattern = frame.end_pattern(M)
    reply = f"{M.begin}\nout\n{end_record(M, 42, flag=flag)}\nafter"
    for offset in range(1, len(reply)):
        chunks = [reply[:offset].encode(), reply[offset:].encode(), b""]

        async def read(chunks=chunks):
            return chunks.pop(0)

        reader = PatternReader(read)
        got = await reader.read_transport_until(pattern)
        assert got == reply[: reply.index("__\nafter") + 2], offset
        assert frame.parse_output(got, cmd="", m=M) == "out"
        assert frame.extract_retcode(got, m=M) == 42
        match = pattern.search(got)
        assert match is not None
        assert match.group(BashFrame.END_FLAG_GROUP) == flag
        assert frame.exec_baseline_present(got, m=M) is (flag != "N")


@pytest.mark.asyncio
async def test_a_caller_group_named_like_the_record_does_not_collide():
    s = await scripted_shell(hang=frozenset(), replies={"ask": ("name?\nq\ndone", 3)})
    r = await s.run_cmd(cmd="ask", expects=[("(?P<code>name)\\?", "x\n"), ("(?P<flag>q)", "y\n")])
    assert (r.timed_out, r.retcode) == (False, 3)
    assert "x\n" in s.written
    assert "y\n" in s.written


@pytest.mark.parametrize("options", ["", "set -u", "set -e", "set -eu"])
def test_establishing_the_exec_state_never_aborts(options):
    """Both modes reach the line's last statement under any options, and keep what they should."""
    kept = f"__otto_base=OUTER; {establish_exec_state(replace=False)}; echo kept=$__otto_base"
    fresh = f"{establish_exec_state(replace=True)}; echo fresh=$__otto_base$__otto_e$__otto_tty."
    unset = f"{establish_exec_state(replace=False)}; echo set=${{__otto_e+x}}"
    script = "\n".join(f"{options}; {line}" if options else line for line in (kept, fresh, unset))
    out = subprocess.run(["sh", "-c", script], capture_output=True, text=True, check=False).stdout
    assert out.splitlines() == ["kept=OUTER", "fresh=.", "set=x"]


@pytest.mark.parametrize("name", PTY_SHELLS)
@pytest.mark.asyncio
async def test_a_typed_run_reads_bang_and_hash_as_a_script_does(name):
    """``!word`` is literal and ``#`` starts a comment on every shell, as in a script (#1346)."""
    async with pty_session(name) as s:
        await reads_bang_and_hash_as_a_script_does(s)


@pytest.mark.parametrize(
    ("name", "rc"),
    [(name, "") for name in PTY_SHELLS] + [(n, rc) for n, rc in RC_EDITING if n in PTY_SHELLS],
)
@pytest.mark.asyncio
async def test_a_tab_typed_while_the_previous_command_runs_arrives_as_a_tab(name, rc, tmp_path):
    """A TAB typed while the terminal is in cooked mode is not taken as completion (#1356).

    The first line blocks on a flag file, so the second is typed while it
    runs: the terminal's line discipline, not the editor, sees its Ctrl-V.
    Whatever the user's rc file bound to TAB, in emacs or vi mode.
    """
    flag = tmp_path / "flag"
    arg = "a\tb\tc"
    async with pty_session(name, rc=rc) as s:
        await s.write_transport(
            data=f"echo started; until [ -e {flag} ]; do sleep 0.05; done; echo released\n"
        )
        await s.read_transport_until(pattern=re.compile(r"started\r?\n"))
        typed = s._frame.typed(cmd=f"printf '%s' '{arg}' | md5sum; echo ty''ped")
        await s.write_transport(data=typed + "\n")
        flag.touch()
        out = await asyncio.wait_for(
            s.read_transport_until(pattern=re.compile(r"typed\r?\n")), timeout=10
        )
    assert "released" in out
    assert hashlib.md5(arg.encode(), usedforsecurity=False).hexdigest() in out, out


def _own_frames(base):
    """A subclass of *base* re-spelling frame and frame_exec, so only the new check judges it."""

    class Own(base):
        type_name = "own-launch"

        def frame(self, cmd, *, m):
            return f"{m.begin}\n{cmd}\n{m.end_prefix}\n"

        def frame_exec(self, cmd, *, m, stdin_eof, restore, credential=False):
            return self.frame(cmd, m=m)

    return Own


def test_only_the_bash_family_reads_its_frame_before_running():
    frames = (CommandFrame, BashFrame, AshFrame, ZephyrFrame, ZephyrSerialFrame, RawFrame)
    assert [f.reads_frame_before_running for f in frames] == [
        False,
        True,
        True,
        False,
        False,
        False,
    ]


def test_only_the_bash_family_brackets_a_launch():
    frames = (CommandFrame, BashFrame, AshFrame, ZephyrFrame, ZephyrSerialFrame, RawFrame)
    assert [_launch_is_bracketed(f) for f in frames] == [False, True, True, False, False, False]


def test_a_value_that_is_not_a_bool_is_refused():
    class Odd(ZephyrFrame):
        type_name = "odd-launch"
        reads_frame_before_running = 1  # type: ignore[assignment]

    with pytest.raises(TypeError, match="reads_frame_before_running must be a bool"):
        _check_frame_class("odd-launch", Odd)


def test_a_frame_override_that_inherits_true_is_accepted_and_launches_bare():
    own = _own_frames(BashFrame)
    _check_frame_class("own-launch", own)
    assert not _launch_is_bracketed(own)


def test_a_subclass_of_an_unstated_frame_override_launches_bare_too():
    below = type("Below", (_own_frames(AshFrame),), {"type_name": "below"})
    _check_frame_class("below", below)
    assert not _launch_is_bracketed(below)


class _FrameMixin:
    def frame(self, cmd, *, m):
        return f"{m.begin}\n{cmd}\n{m.end_prefix}\n"

    def frame_exec(self, cmd, *, m, stdin_eof, restore, credential=False):
        return self.frame(cmd, m=m)


def test_a_mixin_that_supplies_frame_ahead_of_bash_launches_bare():
    class Mixed(_FrameMixin, BashFrame):
        type_name = "mixed-launch"

    _check_frame_class("mixed-launch", Mixed)
    assert not _launch_is_bracketed(Mixed)


def test_restating_true_ahead_of_a_mixin_opts_in():
    class Mixed(_FrameMixin, BashFrame):
        type_name = "mixed-launch"
        reads_frame_before_running = True

    _check_frame_class("mixed-launch", Mixed)
    assert _launch_is_bracketed(Mixed)


@pytest.mark.parametrize("value", [True, False])
def test_a_frame_override_that_states_the_attribute_brackets_as_stated(value):
    own = _own_frames(BashFrame)
    own.reads_frame_before_running = value
    _check_frame_class("own-launch", own)
    assert _launch_is_bracketed(own) is value


def test_an_inherited_true_with_frame_untouched_is_accepted():
    _check_frame_class("ash", AshFrame)
    assert _launch_is_bracketed(AshFrame)
