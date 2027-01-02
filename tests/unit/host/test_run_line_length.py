"""``Host.run()`` refuses a line the terminal would truncate on an ash host.

The ``run-command-line-length`` record in
:data:`~otto.host.userland.GAPS` says what happens without this guard: a
line over the terminal's canonical-mode buffer is SILENTLY TRUNCATED, a
different and shorter command runs, and its success is reported as the
caller's. That is the only place otto was knowingly wrong in the quiet
direction, and this module pins the conversion of it into a refusal.

**Three things are under test, and they fail in different directions.**

1. The refusal fires, up front, with the record's own evidence in it. A
   silent truncation is the failure this replaces; a refusal that says
   "command failed" without naming the buffer would be barely better.
2. The bound is on the TYPED LINE, not on the caller's command. otto wraps
   every command in BEGIN/END sentinels before typing it
   (:meth:`~otto.host.command_frame.BashFrame.frame`), so a command
   comfortably under the bound can still frame into a line over it. A guard that
   measured ``len(cmd)`` would leave a band of commands silently truncated —
   the exact defect, narrowed rather than closed.
3. The refusal is SCOPED. ``exec(terminal=False)`` on ssh has no pty and is
   unaffected, and :class:`~otto.host.transfer.shell.ShellFileTransfer` rides
   otto's own ``exec()`` on that same session with 5534-character lines as a
   matter of routine. A guard that reached those
   would break every file transfer to the devices this whole workstream
   exists to support.

Nothing here talks to a device. The guard is deliberately placed above
``_ensure_session``, so a manager with no transport at all is enough to drive
it — which is also the point: nothing was attempted, not even a connection.
"""

import base64
import re
import traceback
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from otto.host import session as session_mod
from otto.host import userland
from otto.host.command_frame import (
    AshFrame,
    BashFrame,
    ExecInput,
    ExecRestore,
    SessionMarkers,
    ZephyrFrame,
)
from otto.host.element import Element
from otto.host.errors import UnsupportedOnUserlandError
from otto.host.host import ElevatedCommand
from otto.host.login_proxy import Cred
from otto.host.recursive_transfer import walk_script
from otto.host.session import (
    _SESSION_ID_LEN,
    SessionManager,
    ShellSession,
    _command_line_length,
    _synthetic_lines,
    framed_line_overhead,
    refuse_if_typed_line_would_be_cut,
    render_payload,
    typed_line_budget,
    typed_line_ceiling,
    typed_line_room,
)
from otto.host.terminal_mapping import Measurement
from otto.host.transfer.shell import Base64Codec
from otto.host.unix_host import UnixHost
from otto.host.userland import (
    ASH_ECHOING_LINE_MAX,
    MEASURED_BROKEN,
    PTY_TYPED_LINE_MAX,
    UNTESTED,
    Gap,
    gap_for,
)
from otto.logger.mode import LogMode
from otto.result import CommandResult
from otto.utils import Status
from tests.unit.host._sessions import session_manager
from tests.unit.host.test_terminal_switch import _EitherConnection, _unix

if TYPE_CHECKING:
    from otto.host.connections import ConnectionManager
    from tests._fixtures.interactive_shell import TypedWorkShellLines

SURFACE = "run-command-line-length"
"""The registry record this guard is the first product consumer of."""


_ADVICE = "`exec(..., terminal=False)` types into a session with no terminal and no line limit"
"""The way out a refusal names where ``exec(..., terminal=False)`` would carry the call."""

_SPLIT = "an `exec()` of this call has a terminal too, so split it"
"""The way out a refusal names everywhere else."""


class _StubSession(ShellSession):
    """Already-initialized session that records what it was asked to run.

    No transport and no handshake: this module is about what otto decides
    BEFORE it types anything, so the only interesting thing a session can do
    here is report that it was reached at all.
    """

    def __init__(self, *args, echoes: bool = False, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.ran: list[str] = []
        self._echoes = echoes

    async def open_transport(self) -> None: ...
    async def write_transport(self, data: str) -> None: ...

    async def _take_unread(self) -> str:
        return ""

    async def read_transport_until(self, pattern):  # pragma: no cover - never reads
        raise AssertionError("stub does not read")

    async def close(self) -> None:
        self._alive = False
        self._initialized = False

    async def _ensure_initialized(self) -> None:
        # What the handshake would have measured: echo off on the sunny path,
        # or still on where `stty -echo` failed (*echoes*).
        self._terminal = Measurement("onlcr", calibrated=True, echoes=self._echoes)
        self._initialized = True
        self._alive = True

    async def run_cmd(
        self,
        cmd,
        expects=None,
        timeout=None,
        on_output=None,
        redact=False,
        write_progress=None,
        exec_input=None,
    ) -> CommandResult:
        self.ran.append(cmd)
        return CommandResult(status=Status.Success, output="", command=cmd, retcode=0)


def _manager(
    frame,
    *,
    term: str = "ssh",
    name: str = "bb1",
    echoes: bool = False,
    terminal: bool = True,
    manager_terminal: bool | None = None,
):
    """A SessionManager wired to a recording stub, with *frame* as its dialect.

    Its sessions measure echo off at their handshake, or still on with *echoes*.
    They read a terminal unless *terminal* is false; the manager is told the
    same unless *manager_terminal* says otherwise.
    """
    sessions: list[_StubSession] = []

    def factory() -> _StubSession:
        session = _StubSession(command_frame=frame, echoes=echoes, terminal=terminal)
        sessions.append(session)
        return session

    mgr = session_manager(
        connections=cast("ConnectionManager", SimpleNamespace(term=term, proxy_hops=[])),
        name=name,
        command_frame=frame,
        session_factory=factory,
        types_into_terminal=terminal if manager_terminal is None else manager_terminal,
    )
    return mgr, sessions


@pytest.mark.asyncio
async def test_a_session_that_reads_a_pipe_is_not_refused_a_long_line():
    """A pipe has no line buffer: an ash host's session without a terminal types any length."""
    mgr, sessions = _manager(AshFrame(), terminal=False)
    cmd = "echo " + "x" * 5000
    await mgr.run_cmd(cmd=cmd)
    assert [session.ran for session in sessions] == [[cmd]]


@pytest.mark.asyncio
async def test_an_open_pipe_session_answers_for_itself_before_the_manager_does():
    """Once a session is open, the manager's own mode no longer refuses on its behalf."""
    mgr, sessions = _manager(AshFrame(), terminal=False, manager_terminal=True)
    await mgr.run_cmd(cmd="true")
    cmd = "echo " + "x" * 5000
    await mgr.run_cmd(cmd=cmd)
    assert sessions[0].ran == ["true", cmd]


@pytest.mark.asyncio
async def test_the_refusal_after_the_open_asks_the_session_not_the_manager():
    """A manager told "no terminal" whose session reads one still refuses once it is open."""
    mgr, sessions = _manager(AshFrame(), terminal=True, manager_terminal=False)
    with pytest.raises(UnsupportedOnUserlandError):
        await mgr.run_cmd(cmd="echo " + "x" * 5000)
    assert [session.ran for session in sessions] == [[]]


def _framing_overhead(frame) -> int:
    """Characters the frame's own sentinels add to the line the command is typed on."""
    markers = SessionMarkers.for_session(session_id="0" * _SESSION_ID_LEN)
    lines = frame.frame("CMD", m=markers).rstrip("\n").split("\n")
    return len(next(line for line in lines if "CMD" in line)) - len("CMD")


def _exec_overhead(frame, shared: bool) -> int:
    """Characters the exec frame adds to the command's line in the session *shared* names."""
    typed = ExecInput(stdin_eof=True, restore=SessionManager._exec_restore_for(shared))
    return framed_line_overhead(frame, exec_input=typed)


# ===========================================================================
# The refusal itself
# ===========================================================================


class TestAnAshHostRefusesInsteadOfTruncating:
    """The headline behaviour: loud and up front, where it used to be silent."""

    @pytest.mark.asyncio
    async def test_an_overlong_command_is_refused(self) -> None:
        mgr, sessions = _manager(AshFrame())
        with pytest.raises(UnsupportedOnUserlandError):
            await mgr.run_cmd(cmd="echo " + "x" * 5000)
        assert sessions == [], (
            "the refusal must happen before a session is built: `nothing was attempted` "
            "is the one thing this exception means that the other host errors do not"
        )

    @pytest.mark.asyncio
    async def test_the_message_is_rendered_from_the_registry_record(self) -> None:
        """Not a hand-written string: the record's own reason, evidence and anchor."""
        gap = gap_for(SURFACE)
        assert gap is not None
        assert gap.status == MEASURED_BROKEN
        mgr, _ = _manager(AshFrame())
        with pytest.raises(UnsupportedOnUserlandError) as excinfo:
            await mgr.run_cmd(cmd="echo " + "x" * 5000)
        message = str(excinfo.value)
        assert SURFACE in message
        assert gap.reason in message
        assert gap.measured_on in message
        assert gap.docs_anchor in message

    @pytest.mark.asyncio
    async def test_the_message_names_the_host_the_numbers_and_the_way_out(self) -> None:
        """An operator has to be able to act on this without reading the source."""
        mgr, _ = _manager(AshFrame(), name="edge-router-3")
        with pytest.raises(UnsupportedOnUserlandError) as excinfo:
            await mgr.run_cmd(cmd="echo " + "x" * 5000)
        message = str(excinfo.value)
        assert "edge-router-3" in message
        assert str(PTY_TYPED_LINE_MAX) in message
        assert _SPLIT in message, "a factory-built session has no exec without a terminal"
        assert str(5005) in message, "the refusal must state the command's own length"

    @pytest.mark.asyncio
    async def test_on_a_console_the_way_out_is_to_split_not_exec(self) -> None:
        """A console's exec types into this same session, so advising it would be false."""
        mgr, sessions = _manager(AshFrame(), term="console", name="bb1350")
        with pytest.raises(UnsupportedOnUserlandError) as excinfo:
            await mgr.exec_on_default_session(
                cmd="echo " + "x" * 5000,
                timeout=10.0,
                log=LogMode.NORMAL,
            )
        message = str(excinfo.value)
        assert "`exec(..., terminal=False)` types into" not in message
        assert "split it" in message
        assert sessions == []
        assert str(5005) in message, "the refusal must state the command's own length"

    @pytest.mark.asyncio
    async def test_flipping_the_record_to_untested_stops_the_refusal(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Proof the REGISTRY decides, not a constant that happens to sit nearby.

        This is the whole claim of the change — the table became load-bearing.
        If the guard kept refusing with the record downgraded, it would be a
        hard-coded block wearing the registry's message.
        """
        gap = gap_for(SURFACE)
        assert gap is not None
        downgraded = Gap(
            surface=gap.surface,
            status=UNTESTED,
            reason=gap.reason,
            measured_on="",
            queued_for=gap.queued_for,
        )
        monkeypatch.setattr(userland, "GAPS", [downgraded])
        mgr, sessions = _manager(AshFrame())
        result = await mgr.run_cmd(cmd="echo " + "x" * 5000)
        assert result.is_ok
        assert sessions, "no session was built, so the command was never sent"
        assert sessions[0].ran, "the command should have been sent"


# ===========================================================================
# The bound is on the line otto TYPES, not on the command the caller passed
# ===========================================================================


class TestTheBoundIsTheTypedLine:
    """``frame()`` adds sentinels before anything is typed; they count."""

    def test_the_framing_is_not_free(self) -> None:
        """Premise for the two tests below — fails loudly if framing ever goes away."""
        assert _framing_overhead(AshFrame()) > 0

    def test_the_bound_is_the_number_that_was_measured(self) -> None:
        """A LITERAL, because every other assertion here derives from the constant.

        Every other test in this module computes its boundary as
        ``PTY_TYPED_LINE_MAX - overhead`` and so moves with the constant. That
        is the shape of guard that pins a mechanism and lets the NUMBER drift,
        and the number is the whole measurement here: widening it by one
        re-opens the silent truncation for a one-character band.

        4095 was measured on 2026-11-13 through otto's own session on every
        BusyBox guest and route the bed has: 4095 intact, 4096 cut to 4095.
        The two registry assertions stop the constant and the record's prose
        from disagreeing, which is the realistic way this rots.
        """
        assert PTY_TYPED_LINE_MAX == 4095, (
            "4095 is the kernel's canonical-mode buffer less the newline, as measured on "
            "the BusyBox bed, not a budget otto chose. It may only change when a new "
            "measurement says something else -- see PTY_TYPED_LINE_MAX's own docstring."
        )
        gap = gap_for(SURFACE)
        assert gap is not None
        assert str(PTY_TYPED_LINE_MAX) in gap.reason, (
            "the record's reason must state the same bound the guard enforces"
        )
        assert str(PTY_TYPED_LINE_MAX + 1) in gap.measured_on, (
            "the record's measurement must state the first length that truncated, and it "
            "has to be one past the bound the guard enforces"
        )

    @pytest.mark.asyncio
    async def test_a_line_past_the_line_editors_1022_is_sent_on_ash(self) -> None:
        """BusyBox ash's 1022-character line editor does not bound what otto types.

        The editor engages only while the terminal echoes, and otto's handshake
        turns echo off before any command (measured 2026-11-13: 4095 intact
        after the handshake, 1022 after ``stty echo``). A 2000-character
        command used to be refused here; it is a working command.
        """
        mgr, sessions = _manager(AshFrame())
        result = await mgr.run_cmd(cmd="echo " + "x" * 2000)
        assert result.is_ok
        assert sessions[0].ran == ["echo " + "x" * 2000]

    @pytest.mark.asyncio
    async def test_a_command_under_the_bound_is_still_refused_once_framed(self) -> None:
        """The band a ``len(cmd) > 4095`` guard would leave silently truncated.

        A 4070-character command is under the terminal's 4095 all by itself and
        would sail past the naive guard, but otto types it inside its own
        BEGIN/END sentinels and the line that actually reaches ash is over.
        """
        cmd = "x" * 4070
        assert len(cmd) < PTY_TYPED_LINE_MAX
        assert len(cmd) + _framing_overhead(AshFrame()) > PTY_TYPED_LINE_MAX
        mgr, sessions = _manager(AshFrame())
        with pytest.raises(UnsupportedOnUserlandError):
            await mgr.run_cmd(cmd=cmd)
        assert sessions == []

    @pytest.mark.asyncio
    async def test_the_boundary_is_exact_in_both_directions(self) -> None:
        """One character either side of the measurement, and they must differ.

        A guard that is merely "somewhere around a thousand" would pass a
        one-sided test. Both rows run against the same manager shape, so the
        only difference between green and red is the single character.
        """
        budget = PTY_TYPED_LINE_MAX - _framing_overhead(AshFrame())

        mgr, sessions = _manager(AshFrame())
        result = await mgr.run_cmd(cmd="x" * budget)
        assert result.is_ok
        assert sessions[0].ran == ["x" * budget]

        mgr, sessions = _manager(AshFrame())
        with pytest.raises(UnsupportedOnUserlandError):
            await mgr.run_cmd(cmd="x" * (budget + 1))
        assert sessions == []

    @pytest.mark.asyncio
    async def test_a_multi_line_script_is_judged_by_its_longest_line(self) -> None:
        """The editor's buffer holds ONE line; a script is many.

        Summing a here-doc's total would refuse a script every line of which
        the device handles perfectly well.
        """
        script = "\n".join(["x" * 400] * 12)
        assert len(script) > PTY_TYPED_LINE_MAX
        mgr, sessions = _manager(AshFrame())
        result = await mgr.run_cmd(cmd=script)
        assert result.is_ok
        assert sessions[0].ran == [script]

    @pytest.mark.asyncio
    async def test_one_overlong_line_inside_a_script_is_enough(self) -> None:
        script = "\n".join(["x" * 400, "y" * 5000, "x" * 400])
        mgr, _ = _manager(AshFrame())
        with pytest.raises(UnsupportedOnUserlandError):
            await mgr.run_cmd(cmd=script)

    def test_the_probe_markers_are_the_length_a_real_session_uses(self) -> None:
        """The guard sizes the framing without a session; that has to be honest.

        It renders the frame against a synthetic marker set because it runs
        before any session exists. Only the LENGTH matters, and this pins it
        against what a real session actually builds.

        Read as a DIVERGENCE check, not as a check on the number 12. Changing
        ``_SESSION_ID_LEN`` alone moves both sides together and is harmless —
        measured: with it set to 16 every test in this module stayed green,
        because the constant is genuinely shared. What it catches is one side
        going its own way: a ``ShellSession`` that slices its own literal, or a
        guard that keeps a stale copy. Then the guard's budget silently differs
        from the line otto actually types, in whichever direction the drift
        went, and nothing else here would notice.
        """
        session = _StubSession(command_frame=AshFrame())
        assert len(session._session_id) == _SESSION_ID_LEN, (
            "a real session no longer builds its id from _SESSION_ID_LEN, so the guard is "
            "sizing otto's framing against markers of a length nothing uses"
        )
        lines = session._frame.frame("CMD", m=session._markers).rstrip("\n").split("\n")
        real = len(next(line for line in lines if "CMD" in line)) - len("CMD")
        assert real == _framing_overhead(AshFrame())


# ===========================================================================
# Scope: this dialect, and this path
# ===========================================================================


class TestTheRefusalIsScoped:
    """Refusing something that works is the expensive mistake, not the cheap one."""

    @pytest.mark.parametrize("frame", [BashFrame(), ZephyrFrame()], ids=["bash", "zephyr"])
    @pytest.mark.asyncio
    async def test_another_dialect_is_not_refused(self, frame) -> None:
        """The refusal is measured only on ash, so it fires only on ash.

        bash reads its line in raw mode through readline, and the 2026-08-13
        pty harness carried 18437 characters into it and 20000+ into dash; a
        refusal there would decline commands that run.
        """
        mgr, sessions = _manager(frame)
        result = await mgr.run_cmd(cmd="echo " + "x" * 5000)
        assert result.is_ok
        assert sessions[0].ran

    @pytest.mark.asyncio
    async def test_exec_is_not_refused_on_an_ash_host(self, tmp_path) -> None:
        """``exec(terminal=False)`` on ssh runs on a session with no pty: no line editor sees it.

        ``terminal=False``: a user's unset ``exec`` now runs under a terminal,
        whose line editor would cut this line, and the session without one is
        what is under test. The number is ``ShellFileTransfer``'s own chunk
        line, which it emits routinely against exactly these devices on that
        same session. If this ever refuses, every file transfer to a BusyBox
        target stops working.
        """
        host = _unix()
        conn = _EitherConnection(tmp_path)
        host._connections.ssh = AsyncMock(return_value=conn)  # ty: ignore[invalid-assignment]
        host._session_mgr._command_frame = AshFrame()
        # BSD wc pads its count; tr leaves the bare number on every platform.
        line = "printf '%s' '" + "A" * 5500 + "' | wc -c | tr -d ' '"
        try:
            result = await host.exec(line, log=LogMode.NORMAL, terminal=False)
        finally:
            await host.close()
            await conn.reap()
        assert result.is_ok
        assert result.output == "5500"
        assert [asked.get("request_pty") for asked in conn.asked] == [False]

    @pytest.mark.asyncio
    async def test_a_pooled_exec_over_the_line_is_refused_before_anything_is_typed(self) -> None:
        """A pooled shell session is line-edited like ``run``'s, so it is refused like it.

        Every telnet ``exec`` (and every one on a proxied login) types into a
        pooled SHELL session.
        The line is measured in the exec frame it is typed in, against the
        acquired session's echo fact, and refused before the session sees it.
        The advice names no ``exec()`` escape: there is none on this route.
        """
        mgr, sessions = _manager(AshFrame(), term="telnet", echoes=True)
        with pytest.raises(UnsupportedOnUserlandError) as excinfo:
            await mgr.exec_pooled(
                cmd="a" * 5000,
                timeout=5,
                log=LogMode.QUIET,
                exec_input=ExecInput(stdin_eof=True),
            )
        assert all(s.ran == [] for s in sessions)
        message = str(excinfo.value)
        assert "`exec(..., terminal=False)` types into" not in message
        assert _SPLIT in message

    @pytest.mark.asyncio
    async def test_a_pooled_exec_within_the_line_is_typed(self) -> None:
        """The control: a pooled exec under its budget reaches the session unchanged."""
        mgr, sessions = _manager(AshFrame(), term="telnet", echoes=True)
        budget = mgr.line_budget(shared=False)
        assert budget is not None
        cmd = "a" * budget
        result = await mgr.exec_pooled(
            cmd=cmd,
            timeout=5,
            log=LogMode.QUIET,
            exec_input=ExecInput(stdin_eof=True),
        )
        assert result.is_ok
        assert sessions[0].ran == [cmd]

    @pytest.mark.asyncio
    async def test_a_named_session_is_refused_as_run_is(self) -> None:
        """``Host.run()``'s path and a named session's ``run()`` refuse the same line alike.

        One check (``_log_and_run``) for both, against the session's own frame
        and measured echo, so the message is the same and nothing is typed.
        """
        line = "echo " + "x" * 5000
        mgr, sessions = _manager(AshFrame())
        with pytest.raises(UnsupportedOnUserlandError) as from_run:
            await mgr.run_cmd(cmd=line)
        session = await mgr.open_session(name="monitor")
        with pytest.raises(UnsupportedOnUserlandError) as from_named:
            await session.run(line)
        assert str(from_named.value) == str(from_run.value)
        assert all(s.ran == [] for s in sessions)


class TestRunAndExecShareOneFramedStep:
    """``run()`` and a pooled ``exec()`` type their framed command through one function.

    ``SessionManager._run_framed`` makes the measured refusal and stamps the
    route; each caller only chooses and releases its session.
    """

    @staticmethod
    def _spy(monkeypatch) -> list[str]:
        calls: list[str] = []
        real = SessionManager._run_framed

        async def spy(self, session, cmd, **kwargs):
            calls.append(cmd)
            return await real(self, session, cmd, **kwargs)

        monkeypatch.setattr(SessionManager, "_run_framed", spy)
        return calls

    @staticmethod
    def _raised_in_the_shared_step(excinfo) -> bool:
        names = [entry.name for entry in excinfo.traceback]
        # The shared step's line refusals live in `_refuse_line`, which only it
        # (and an application launch's own pre-check) calls.
        return any(
            (a, b, c) == ("_log_and_run", "_refuse_line", "refuse_if_typed_line_would_be_cut")
            for a, b, c in zip(names, names[1:], names[2:], strict=False)
        )

    @pytest.mark.asyncio
    async def test_a_run_passes_through_it_once(self, monkeypatch) -> None:
        calls = self._spy(monkeypatch)
        mgr, sessions = _manager(AshFrame())
        result = await mgr.run_cmd(cmd="true")
        assert result.is_ok
        assert calls == ["true"]
        assert sessions[0].ran == ["true"]

    @pytest.mark.asyncio
    async def test_a_pooled_exec_passes_through_it_once(self, monkeypatch) -> None:
        calls = self._spy(monkeypatch)
        mgr, sessions = _manager(AshFrame(), term="telnet")
        result = await mgr.exec_pooled(
            cmd="true",
            timeout=5,
            log=LogMode.QUIET,
            exec_input=ExecInput(stdin_eof=True),
        )
        assert result.is_ok
        assert calls == ["true"]
        assert [s.ran for s in sessions] == [["true"]]

    @pytest.mark.asyncio
    async def test_a_run_the_echo_cuts_is_refused_in_it(self) -> None:
        """Under the widest ceiling, over the echoing session's: refused once measured."""
        cmd = "a" * 2000
        assert len(cmd) + _framing_overhead(AshFrame()) < PTY_TYPED_LINE_MAX
        mgr, sessions = _manager(AshFrame(), echoes=True)
        with pytest.raises(UnsupportedOnUserlandError) as excinfo:
            await mgr.run_cmd(cmd=cmd)
        assert self._raised_in_the_shared_step(excinfo)
        assert [s.ran for s in sessions] == [[]]

    @pytest.mark.asyncio
    async def test_a_pooled_exec_the_echo_cuts_is_refused_in_it(self) -> None:
        mgr, sessions = _manager(AshFrame(), term="telnet", echoes=True)
        with pytest.raises(UnsupportedOnUserlandError) as excinfo:
            await mgr.exec_pooled(
                cmd="a" * 2000,
                timeout=5,
                log=LogMode.QUIET,
                exec_input=ExecInput(stdin_eof=True),
            )
        assert self._raised_in_the_shared_step(excinfo)
        assert all(s.ran == [] for s in sessions)
        # The refusal typed nothing, so the keep-or-close rule kept the live
        # session on its free-list: it is not left checked out.
        idle = [h._session for pool in mgr._exec_pools.values() for h in pool]
        assert idle == sessions
        assert all(s.alive for s in sessions)


# ===========================================================================
# The other half of the same measurement: a BUDGET, for a caller that
# generates its own command lines
# ===========================================================================


def _planned_budget(host: UnixHost) -> int | None:
    """The line budget of the session an ``exec()`` that needs no terminal takes on *host*.

    That is the session of otto's own commands (the shell transfer's chunks)
    and of a user's ``terminal=False``.
    """
    return host._session_mgr.line_budget(
        shared=host._shares_one_line(), plain=host._exec_plain(user=None, needs_shell=False)
    )


class TestTheExecLineBudget:
    """``line_budget`` for an ``exec`` answers what the refusal above declines to.

    THE TWO ARE THE SAME MEASUREMENT WITH DIFFERENT VERBS, and the difference
    is who wrote the command. ``run()``'s caller wrote it and can shorten it,
    so a refusal is right. :class:`~otto.host.transfer.shell.ShellFileTransfer`
    GENERATES its command lines -- one per chunk -- so a refusal would stop
    every transfer to the devices the backend exists for. Handed a number
    instead, it emits a shorter line and the transfer works. The budget is
    measured in the exec frame the session types, so a chunk at the budget also
    passes the pooled exec's refusal.

    Nothing here talks to a device either: the budget is a function of the
    session and the frame, both of which are known before anything is connected.
    """

    def test_a_telnet_host_is_budgeted_by_the_ptys_ceiling(self) -> None:
        mgr, _ = _manager(BashFrame(), term="telnet")
        assert mgr.line_budget(shared=False) == PTY_TYPED_LINE_MAX - _exec_overhead(
            BashFrame(), False
        )

    def test_an_ssh_host_has_no_budget_at_all(self) -> None:
        """``None`` is the answer that keeps the path that was never broken still.

        The transfer's own ``exec`` runs on a session without a pty there (the
        plan's ``plain``), so no line discipline
        sees the command and the shell backend keeps sending full chunks --
        the 9000-character exec ceiling the retired dropbear rig measured (see
        ``otto.host.transfer.shell``'s module docstring, which records both the
        number and the fact that no test can re-take it) is a bound on the whole
        command, not a per-line budget, and it is not this property's business.
        """
        assert _planned_budget(_unix()) is None

    def test_a_proxied_login_is_budgeted_on_ssh_too(self) -> None:
        """The case that makes ``term`` the wrong thing to read.

        A proxied login cannot use the raw exec channel at all -- it
        authenticates as the direct cred and cannot replay the hops -- so
        ``exec`` routes through the pooled shell even here. A caller that
        predicted the budget from ``term == "telnet"`` would hand this host
        ``None`` and emit exactly the line that wedges.
        """
        mgr = session_manager(
            connections=cast("ConnectionManager", SimpleNamespace(term="ssh", proxy_hops=["v"])),
            name="bb1",
            command_frame=BashFrame(),
        )
        assert mgr.line_budget(shared=False) == PTY_TYPED_LINE_MAX - _exec_overhead(
            BashFrame(), False
        )

    def test_an_ash_host_with_no_session_yet_gets_the_echoing_ceiling(self) -> None:
        """Before any session measured echo off, an ash host plans on 1022.

        Nothing has shown the terminal stops echoing, and BusyBox ash's line
        editor cuts at 1022 while it echoes. A transfer planned this early
        only sends shorter chunks.
        """
        ash, _ = _manager(AshFrame(), term="telnet")
        assert ash.line_budget(shared=False) == ASH_ECHOING_LINE_MAX - _exec_overhead(
            AshFrame(), False
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("echoes", "ceiling"), [(False, PTY_TYPED_LINE_MAX), (True, ASH_ECHOING_LINE_MAX)]
    )
    async def test_an_open_ash_session_sets_the_budget_by_its_echo(self, echoes, ceiling) -> None:
        """Once a session measured echo off, the kernel's 4095; still echoing, the editor's 1022."""
        ash, _ = _manager(AshFrame(), term="telnet", echoes=echoes)
        await ash.run_cmd(cmd="true")
        assert ash.line_budget(shared=False) == ceiling - _exec_overhead(AshFrame(), False)

    def test_the_budget_is_exactly_what_frames_inside_the_ceiling(self) -> None:
        """The RELATIONSHIP, in both directions, so an off-by-one cannot pass.

        A command of exactly the budget must type as a line of exactly the
        ceiling, and one character more must be over it. Nothing here retypes
        either number: both sides are computed from the frame the manager
        actually holds, which is what makes this a guard on the arithmetic
        rather than on the constants.
        """
        frame = BashFrame()
        mgr, _ = _manager(frame, term="telnet")
        budget = mgr.line_budget(shared=False)
        assert budget is not None
        markers = SessionMarkers.for_session(session_id="0" * _SESSION_ID_LEN)

        typed = ExecInput(stdin_eof=True, restore=SessionManager._exec_restore_for(False))

        def longest_typed_line(cmd: str) -> int:
            payload = render_payload(frame, cmd, m=markers, exec_input=typed, terminal=True)
            return max(len(line) for line in payload.rstrip("\n").split("\n"))

        assert longest_typed_line("x" * budget) == PTY_TYPED_LINE_MAX
        assert longest_typed_line("x" * (budget + 1)) == PTY_TYPED_LINE_MAX + 1

    def test_the_route_is_read_when_asked_rather_than_cached(self) -> None:
        """``term`` has a setter, and a proxied login can be re-targeted.

        A budget resolved once at construction would answer for the host as it
        was, which on a host whose term was switched after its transfer backend
        was built is the wrong answer in the expensive direction.
        """
        connections = SimpleNamespace(term="ssh", proxy_hops=[])
        host = _unix()
        host._session_mgr._connections = cast("ConnectionManager", connections)
        host._session_mgr._command_frame = BashFrame()
        assert _planned_budget(host) is None
        connections.term = "telnet"
        assert _planned_budget(host) == PTY_TYPED_LINE_MAX - _exec_overhead(BashFrame(), False)

    def test_line_room_is_none_without_a_terminal_and_budgeted_with_one(self) -> None:
        """No line discipline answers ``None``; a terminal answers the room of its session's frame.

        The default session's exec restores the terminal as it found it
        (``START``), which types more than a pooled session's ``BASELINE``,
        so the two rooms differ by exactly that.
        """
        mgr, _ = _manager(BashFrame(), term="telnet")
        assert mgr.line_room(cmd="x", shared=False, plain=True) is None
        assert mgr.line_room(cmd="x", shared=True, plain=True) is None
        piped, _ = _manager(BashFrame(), term="telnet", manager_terminal=False)
        assert piped.line_room(cmd="x", shared=False) is None
        assert piped.line_room(cmd="x", shared=True) is None

        def room(restore: ExecRestore) -> int:
            typed = ExecInput(stdin_eof=True, restore=restore)
            return typed_line_room(BashFrame(), "x", echoes=True, exec_input=typed)

        pooled = mgr.line_room(cmd="x", shared=False)
        shared = mgr.line_room(cmd="x", shared=True)
        assert pooled == room(ExecRestore.BASELINE)
        assert shared == room(ExecRestore.START)
        assert shared != pooled


# ===========================================================================
# End to end, through the profile a lab entry actually declares
# ===========================================================================


class TestThroughAHostBuiltFromLabData:
    """`os_type: busybox` is what a user writes; the chain has to reach the guard."""

    @pytest.mark.asyncio
    async def test_host_run_refuses_on_a_busybox_profile_host(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The whole chain: lab entry -> profile -> ash frame -> guard, no transport.

        ``_ensure_session`` is stubbed to a hard failure rather than left
        alone, for two reasons that both matter. It ASSERTS the refusal
        precedes connecting, which is the "nothing was attempted" claim at
        product level. And it keeps the failure FAST: measured against a build
        with the guard removed, the unstubbed version instead spent 134
        seconds waiting out a real TCP connect to the address in the lab
        entry before failing for the wrong reason.
        """
        from otto.host.factory import create_host_from_dict

        host = create_host_from_dict(
            {
                "os_type": "busybox",
                "ip": "192.0.2.1",
                "creds": [{"login": "v", "password": "v"}],
            },
            element=Element(name="bb1"),
        )
        assert isinstance(host.command_frame, AshFrame)

        async def _no_connecting() -> None:
            raise AssertionError("run() opened a session for a command it had to refuse")

        monkeypatch.setattr(host._session_mgr, "_ensure_session", _no_connecting)
        with pytest.raises(UnsupportedOnUserlandError) as excinfo:
            await host.run("echo " + "x" * 5000)
        assert re.search(r"\bbb1\b", str(excinfo.value))

    @pytest.mark.asyncio
    async def test_host_run_refuses_on_a_unix_host_that_declares_the_ash_frame(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``command_frame: "ash"`` on a plain unix entry reaches the guard, and no probe is asked.

        This is the entry the bed's BusyBox guests carry. The declared frame is
        the whole answer: the session is framed as ash, and the host's
        ``Userland`` reads the same declaration, so nothing asks the device.
        """
        from otto.host.factory import create_host_from_dict

        host = create_host_from_dict(
            {
                "os_type": "unix",
                "command_frame": "ash",
                "ip": "192.0.2.1",
                "creds": [{"login": "v", "password": "v"}],
            },
            element=Element(name="bb1"),
        )
        assert isinstance(host.command_frame, AshFrame)

        async def _no_connecting() -> None:
            raise AssertionError("run() opened a session for a command it had to refuse")

        monkeypatch.setattr(host._session_mgr, "_ensure_session", _no_connecting)
        with pytest.raises(UnsupportedOnUserlandError) as excinfo:
            await host.run("echo " + "x" * 5000)
        assert re.search(r"\bbb1\b", str(excinfo.value))

        asked: list[str] = []

        async def _answers_no(cmd: str, **_kw: object) -> CommandResult:
            asked.append(cmd)
            return CommandResult(status=Status.Error, output="", retcode=1)

        monkeypatch.setattr(host, "exec", _answers_no)
        resolver = host._userland()
        await resolver.resolve()
        assert resolver.command_frame == "ash"
        assert asked, "the round issued nothing, so the next line would pass vacuously"
        assert not [c for c in asked if "BASH_VERSION" in c], asked


def test_the_framing_overhead_is_measured_for_a_frame_that_rewrites_the_command():
    """A frame may quote or escape the command (the getting-started REPL frame types
    `{cmd!r}`), so the command never appears verbatim. Measuring must still answer."""
    from otto.host.command_frame import BashFrame
    from otto.host.session import framed_line_overhead

    class _ReprFrame(BashFrame):
        def frame(self, cmd, *, m):
            return f"print({cmd!r})\n"

    assert framed_line_overhead(_ReprFrame()) == len("print('')")


def test_the_published_framing_numbers_are_the_code_s():
    """The architecture page and the gap's reason both quote the framing overhead
    and the ash line budget. Computed nowhere else, they drifted the last time the
    frame changed (74/948 survived a frame that costs 38): pin them to the code.
    The page also quotes a pooled exec's overhead and budgets, which differ from
    run's: pinned the same way."""
    from otto.host.session import framed_line_overhead
    from tests._fixtures.paths import CHECKOUT_ROOT

    overhead = framed_line_overhead(AshFrame())
    budget = typed_line_budget(AshFrame(), echoes=False)
    assert budget == PTY_TYPED_LINE_MAX - overhead
    page = (CHECKOUT_ROOT / "docs/architecture/subsystems/busybox-support.md").read_text(
        encoding="utf-8"
    )
    gap = gap_for("run-command-line-length")
    assert gap is not None
    for text in (page, gap.reason):
        assert f"{overhead} characters" in text
        assert str(budget) in text
    # The echoing budget the page prints (984) is the code's too.
    assert f"**{typed_line_budget(AshFrame(), echoes=True)}**" in page
    # And a pooled exec's, whose frame adds more to the command's line.
    pooled = ExecInput(stdin_eof=True, restore=SessionManager._exec_restore_for(False))
    assert f"adds {framed_line_overhead(AshFrame(), exec_input=pooled)}," in page
    for echoes in (False, True):
        exec_budget = typed_line_budget(AshFrame(), echoes=echoes, exec_input=pooled)
        assert f"**{exec_budget}**" in page


# ===========================================================================
# The ceiling follows whether the terminal still echoes
# ===========================================================================


class TestTheCeilingFollowsTheEcho:
    """One function decides the typed-line ceiling: the frame and the measured echo fact."""

    @pytest.mark.parametrize(
        ("frame", "echoes", "ceiling"),
        [
            (AshFrame(), True, 1022),
            (AshFrame(), False, 4095),
            (BashFrame(), True, 4095),
            (BashFrame(), False, 4095),
            (None, True, 4095),
        ],
        ids=["ash-echoing", "ash-echo-off", "bash-echoing", "bash-echo-off", "no-frame"],
    )
    def test_the_ceiling_by_frame_and_echo(self, frame, echoes, ceiling) -> None:
        """LITERALS: 1022 and 4095 are the two measurements, not budgets otto chose."""
        assert typed_line_ceiling(frame, echoes=echoes) == ceiling
        assert ASH_ECHOING_LINE_MAX == 1022

    @pytest.mark.parametrize("echoes", [False, True])
    def test_the_budget_is_the_ceiling_less_the_framing(self, echoes) -> None:
        assert typed_line_budget(AshFrame(), echoes=echoes) == typed_line_ceiling(
            AshFrame(), echoes=echoes
        ) - _framing_overhead(AshFrame())

    @pytest.mark.asyncio
    async def test_a_2000_character_run_is_sent_where_echo_is_off(self) -> None:
        mgr, sessions = _manager(AshFrame(), echoes=False)
        result = await mgr.run_cmd(cmd="echo " + "x" * 2000)
        assert result.is_ok
        assert sessions[0].ran == ["echo " + "x" * 2000]

    @pytest.mark.asyncio
    async def test_a_2000_character_run_is_refused_where_the_terminal_still_echoes(self) -> None:
        """The session opens (run() opens it anyway), measures echo on, and nothing is typed."""
        mgr, sessions = _manager(AshFrame(), echoes=True)
        with pytest.raises(UnsupportedOnUserlandError) as excinfo:
            await mgr.run_cmd(cmd="echo " + "x" * 2000)
        assert len(sessions) == 1
        assert sessions[0].ran == [], "nothing may be typed before the check"
        message = str(excinfo.value)
        assert "1022" in message
        assert "still echoes" in message
        assert str(1022 - _framing_overhead(AshFrame())) in message

    @pytest.mark.asyncio
    async def test_the_echoing_boundary_is_exact(self) -> None:
        budget = ASH_ECHOING_LINE_MAX - _framing_overhead(AshFrame())
        mgr, sessions = _manager(AshFrame(), echoes=True)
        assert (await mgr.run_cmd(cmd="x" * budget)).is_ok
        with pytest.raises(UnsupportedOnUserlandError):
            await mgr.run_cmd(cmd="x" * (budget + 1))
        assert sessions[0].ran == ["x" * budget]

    @pytest.mark.asyncio
    async def test_a_short_command_still_runs_after_a_refused_one(self) -> None:
        """The refusal types nothing, so the session it opened is still usable."""
        budget = ASH_ECHOING_LINE_MAX - _framing_overhead(AshFrame())
        mgr, sessions = _manager(AshFrame(), echoes=True)
        with pytest.raises(UnsupportedOnUserlandError):
            await mgr.run_cmd(cmd="x" * (budget + 1))
        assert (await mgr.run_cmd(cmd="echo hi")).is_ok
        assert sessions[0].ran == ["echo hi"]
        assert len(sessions) == 1

    @pytest.mark.asyncio
    async def test_a_bash_session_that_still_echoes_keeps_the_kernels_ceiling(self) -> None:
        """The 1022 cut is BusyBox ash's line editor; bash's lines are not refused."""
        mgr, sessions = _manager(BashFrame(), echoes=True)
        assert (await mgr.run_cmd(cmd="echo " + "x" * 2000)).is_ok
        assert sessions[0].ran


class TestTheMeasuredEchoOfAHost:
    """``SessionManager._measured_echoes`` reads the open sessions: echo off only if all show it."""

    @staticmethod
    def _mgr(*, default_echoes: bool, named_echoes: bool):
        def default() -> _StubSession:
            return _StubSession(command_frame=AshFrame(), echoes=default_echoes)

        def named() -> _StubSession:
            return _StubSession(command_frame=AshFrame(), echoes=named_echoes)

        return session_manager(
            connections=cast("ConnectionManager", SimpleNamespace(term="ssh", proxy_hops=[])),
            name="bb1",
            command_frame=AshFrame(),
            session_factory=default,
            named_session_factory=named,
        )

    @pytest.mark.asyncio
    async def test_a_named_echoing_session_beside_an_echo_off_default_makes_it_true(self) -> None:
        mgr = self._mgr(default_echoes=False, named_echoes=True)
        await mgr.run_cmd(cmd="echo hi")
        assert mgr._measured_echoes() is False
        await mgr.open_session(name="aux")
        assert mgr._measured_echoes() is True

    @pytest.mark.asyncio
    async def test_a_dead_echoing_session_is_ignored(self) -> None:
        mgr = self._mgr(default_echoes=False, named_echoes=True)
        await mgr.run_cmd(cmd="echo hi")
        aux = await mgr.open_session(name="aux")
        assert mgr._measured_echoes() is True
        await aux.close()
        assert mgr._measured_echoes() is False


class TestEachEntryIsMeasuredAsTheLineItTypes:
    """A console's ``exec`` types the exec frame, whose opening is longer than ``run``'s.

    The refusal must measure the payload the session will type
    (:func:`~otto.host.session.render_payload`), so the same command can fit
    ``run``'s budget and still be refused for ``exec``.
    """

    @staticmethod
    def _budgets() -> list[int]:
        from otto.host.session import _BEFORE_ANY_SESSION_ECHOES, framed_line_overhead

        frame = AshFrame()
        ceiling = typed_line_ceiling(frame, echoes=_BEFORE_ANY_SESSION_ECHOES)
        run_budget = ceiling - framed_line_overhead(frame)
        # The exec_input the default session types: with that route's restore.
        typed = SessionManager._with_restore_for(True, ExecInput(stdin_eof=True))
        exec_budget = ceiling - framed_line_overhead(frame, exec_input=typed)
        assert exec_budget < run_budget, "the exec frame's typed line is the longer one"
        return [run_budget, exec_budget]

    async def _drive(self, cmd: str, *, as_exec: bool):
        mgr, sessions = _manager(AshFrame(), term="console", name="bb1350")
        if as_exec:
            await mgr.exec_on_default_session(
                cmd=cmd,
                timeout=10.0,
                log=LogMode.NORMAL,
                exec_input=ExecInput(stdin_eof=True),
            )
        else:
            await mgr.run_cmd(cmd=cmd)
        return sessions

    @pytest.mark.asyncio
    async def test_a_command_between_the_budgets_runs_but_is_refused_as_an_exec(self) -> None:
        run_budget, exec_budget = self._budgets()
        cmd = "echo " + "x" * (exec_budget + 1 - len("echo "))
        assert len(cmd) <= run_budget
        sessions = await self._drive(cmd, as_exec=False)
        assert sessions
        assert sessions[0].ran == [cmd]
        with pytest.raises(UnsupportedOnUserlandError) as excinfo:
            await self._drive(cmd, as_exec=True)
        assert str(PTY_TYPED_LINE_MAX) in str(excinfo.value)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("as_exec", [False, True])
    async def test_a_command_within_the_exec_budget_passes_both(self, as_exec: bool) -> None:
        _, exec_budget = self._budgets()
        cmd = "echo " + "x" * (exec_budget - len("echo "))
        sessions = await self._drive(cmd, as_exec=as_exec)
        assert sessions
        assert sessions[0].ran == [cmd]


# ===========================================================================
# One renderer for what is typed, what is refused and what is budgeted
# ===========================================================================

_EXEC_INPUTS = [
    None,
    ExecInput(stdin_eof=True),
    ExecInput(stdin_eof=False, restore=ExecRestore.START),
]


@pytest.mark.parametrize(
    ("frame", "echoes"), [(BashFrame(), False), (AshFrame(), True), (AshFrame(), False)]
)
@pytest.mark.parametrize("exec_input", _EXEC_INPUTS)
def test_the_command_at_the_budget_fits_and_one_more_is_refused(frame, echoes, exec_input):
    budget = typed_line_budget(frame, echoes=echoes, exec_input=exec_input)
    refuse_if_typed_line_would_be_cut(frame, "a" * budget, echoes=echoes, exec_input=exec_input)
    if isinstance(frame, AshFrame):
        with pytest.raises(UnsupportedOnUserlandError):
            refuse_if_typed_line_would_be_cut(
                frame, "a" * (budget + 1), echoes=echoes, exec_input=exec_input
            )


def test_the_refusal_measures_the_exec_frame_not_a_run_frame():
    n = typed_line_budget(AshFrame(), echoes=True)
    refuse_if_typed_line_would_be_cut(AshFrame(), "a" * n, echoes=True)
    with pytest.raises(UnsupportedOnUserlandError) as excinfo:
        refuse_if_typed_line_would_be_cut(
            AshFrame(),
            "a" * n,
            echoes=True,
            exec_input=ExecInput(stdin_eof=True, restore=ExecRestore.START),
        )
    overhead = framed_line_overhead(
        AshFrame(), exec_input=ExecInput(stdin_eof=True, restore=ExecRestore.START)
    )
    assert f"framing ({overhead} characters)" in str(excinfo.value)


def test_the_synthetic_render_measures_what_a_session_writes():
    real = SessionMarkers.for_session(session_id=uuid4().hex[:_SESSION_ID_LEN])
    synthetic = SessionMarkers.for_session(session_id="0" * _SESSION_ID_LEN)
    for exec_input in (
        None,
        ExecInput(stdin_eof=True),
        ExecInput(stdin_eof=True, restore=ExecRestore.START),
    ):

        def lens(m, exec_input=exec_input):
            payload = render_payload(AshFrame(), "a\nbb", m=m, exec_input=exec_input, terminal=True)
            return [len(x) for x in payload.split("\n")]

        assert lens(real) == lens(synthetic)


def test_a_multiline_command_is_measured_per_physical_line():
    x = ExecInput(stdin_eof=True)
    refuse_if_typed_line_would_be_cut(AshFrame(), "x\n" + "a" * 900, echoes=True, exec_input=x)
    with pytest.raises(UnsupportedOnUserlandError):
        refuse_if_typed_line_would_be_cut(AshFrame(), "a" * 1100 + "\nx", echoes=True, exec_input=x)


_EXEC_LINES = [ExecInput(stdin_eof=True), ExecInput(stdin_eof=True, restore=ExecRestore.START)]
"""A pooled exec's frame and a console's; both type a command as written."""


@pytest.mark.parametrize("exec_input", _EXEC_LINES)
@pytest.mark.parametrize("echoes", [True, False])
def test_every_shell_transfer_chunk_fits_its_exec_line_and_one_quantum_more_does_not(
    echoes, exec_input
):
    codec = Base64Codec("-d")

    def room(cmd):
        return typed_line_room(AshFrame(), cmd, echoes=echoes, exec_input=exec_input)

    n = codec._fitted_chunk_bytes("'/tmp/x'", room)
    cmd = codec._chunk_command(base64.b64encode(b"A" * n).decode(), ">>", "'/tmp/x'")
    refuse_if_typed_line_would_be_cut(AshFrame(), cmd, echoes=echoes, exec_input=exec_input)
    over = codec._chunk_command(base64.b64encode(b"A" * (n + 3)).decode(), ">>", "'/tmp/x'")
    with pytest.raises(UnsupportedOnUserlandError):
        refuse_if_typed_line_would_be_cut(AshFrame(), over, echoes=echoes, exec_input=exec_input)


@pytest.mark.parametrize("exec_input", _EXEC_LINES)
@pytest.mark.parametrize("echoes", [True, False])
def test_a_quoted_command_at_its_room_fits_and_one_more_is_refused(echoes, exec_input):
    """The room is measured on the rendered line, so the command's own quotes are counted."""
    empty = "printf '%s' 'it''s' ''"
    n = typed_line_room(AshFrame(), empty, echoes=echoes, exec_input=exec_input)
    fits = f"printf '%s' 'it''s' '{'a' * n}'"
    refuse_if_typed_line_would_be_cut(AshFrame(), fits, echoes=echoes, exec_input=exec_input)
    with pytest.raises(UnsupportedOnUserlandError):
        refuse_if_typed_line_would_be_cut(
            AshFrame(), fits + "a", echoes=echoes, exec_input=exec_input
        )


@pytest.mark.parametrize("exec_input", [None, *_EXEC_LINES])
@pytest.mark.parametrize("echoes", [True, False])
def test_the_budget_is_the_room_of_an_empty_command(echoes, exec_input):
    assert typed_line_budget(AshFrame(), echoes=echoes, exec_input=exec_input) == typed_line_room(
        AshFrame(), "", echoes=echoes, exec_input=exec_input
    )


def test_a_console_exec_types_a_command_as_a_pooled_exec_does():
    """A command's own quotes cost a console exec what they cost a pooled one: nothing more.

    The two frames differ only by the console's start snapshot and the restore
    variable it names, so the difference in room is one constant for every command.
    """
    start = ExecInput(stdin_eof=True, restore=ExecRestore.START)
    pooled = ExecInput(stdin_eof=True)

    def room(cmd, exec_input):
        return typed_line_room(AshFrame(), cmd, echoes=False, exec_input=exec_input)

    commands = ("aaa", "a'a", "'''\"'\"'''")
    assert len({room(cmd, pooled) - room(cmd, start) for cmd in commands}) == 1
    assert room("aaa", start) == room("a'a", start)


# --- The first line of a new shell fits an echoing ash's line ---------------------


def _first_lines() -> "list[tuple[str, str]]":
    """Every line otto types as the first line of a new shell, named, with a session's markers.

    The handshake of each bash-family frame, with and without the console's
    settings save, and the resync probe a user switch and a login-proxy hop
    type; each with history suppression on and off. On a console whose
    shell outlives the session, each frame's three work-shell lines too: line
    1 with its lead, the start line with its lead, and the entry proof.
    """
    from otto.host.command_frame import AshFrame, BashFrame, SessionMarkers, handshake_prefix
    from otto.host.session import _SESSION_ID_LEN
    from tests._fixtures.interactive_shell import render_probe

    m = SessionMarkers.for_session(session_id="f" * _SESSION_ID_LEN)
    lines = []
    for quiet in (False, True):
        for frame in (BashFrame(), AshFrame()):
            for save in (False, True):
                prefix = handshake_prefix(frame, m, shell_history=not quiet, save_terminal=save)
                name = f"{type(frame).__name__} handshake save={save} quiet={quiet}"
                lines.append((name, frame.handshake(m, prefix=prefix)))
            work = _work_shell_lines(frame, quiet=quiet)
            frame_name = type(frame).__name__
            lines.append((f"{frame_name} work console line 1 quiet={quiet}", work.line_one))
            lines.append((f"{frame_name} work entry proof quiet={quiet}", work.proof))
        lines.append((f"resync quiet={quiet}", render_probe("resync", m, history=quiet)))
    for frame in (BashFrame(), AshFrame()):
        start = _work_shell_lines(frame, quiet=False).start
        lines.append((f"{type(frame).__name__} work start line", start))
    return lines


def _work_shell_lines(frame, *, quiet: bool) -> "TypedWorkShellLines":
    """The lines a session on *frame* enters its work shell with, as the session types them."""
    from tests._fixtures.interactive_shell import typed_work_shell_lines

    return typed_work_shell_lines(frame, quiet=quiet)


@pytest.mark.parametrize(("name", "line"), _first_lines(), ids=[n for n, _ in _first_lines()])
def test_the_first_line_of_a_new_shell_fits_an_echoing_ash(name: str, line: str):
    """A first line longer than an echoing ash's line editor would be cut there."""
    assert len(line) <= ASH_ECHOING_LINE_MAX, f"{name}: {len(line)} characters"


@pytest.mark.parametrize("quiet", [False, True], ids=["kept", "suppressed"])
def test_the_entry_proof_needs_no_script_parsing(quiet: bool):
    """The proof is read before any statement on it runs: it holds no ``!``, ``#`` or TAB.

    So it needs none of the script-parsing statements, which the work
    shell's own handshake carries, and which would not fit beside the
    history suppression it does carry.
    """
    from otto.host.command_frame import AshFrame, BashFrame

    for frame in (BashFrame(), AshFrame()):
        work = _work_shell_lines(frame, quiet=quiet)
        proof = work.proof
        # Each line can run in the person's shell, so each leads, out of an
        # `ignorespace` history.
        assert all(line.startswith(work.lead) for line in (work.line_one, work.start, proof))
        assert frame.script_parsing() not in proof
        assert not any(word in proof for word in ("set +H", "setopt", "bind")), proof
        assert not set(proof) & {"!", "#", "\t"}, proof


def _ash_host(kind: str) -> UnixHost:
    """An ash host of *kind*: a direct ssh login, a proxied one, telnet, or a console."""
    if kind == "console":
        from otto.host.options import ConsoleOptions

        host = _unix(
            "console",
            valid_terms=["console"],
            console_options=ConsoleOptions(server="test1", port=4001),
        )
    elif kind == "proxied":
        host = _unix()
        host._session_mgr._connections = cast(  # ty: ignore[invalid-assignment]
            "ConnectionManager", SimpleNamespace(term="ssh", proxy_hops=[object()])
        )
    else:
        host = _unix(kind)
    host._session_mgr._command_frame = AshFrame()
    return host


@pytest.mark.parametrize(
    ("kind", "escapes"),
    [("ssh", True), ("proxied", False), ("telnet", False), ("console", False)],
)
@pytest.mark.asyncio
async def test_the_refusal_advises_exec_without_a_terminal_only_where_the_host_has_it(
    kind, escapes, tmp_path
) -> None:
    """The ``run()`` refusal's advice is what this host's ``exec(terminal=False)`` does.

    One host drives both: where the advice names ``exec(..., terminal=False)``
    that call carries the same command intact; everywhere else the advice is
    to split it, and that call is refused by name.
    """
    from otto.host.errors import UnsupportedOptionError

    host = _ash_host(kind)
    conn = _EitherConnection(tmp_path)
    host._connections.ssh = AsyncMock(return_value=conn)  # ty: ignore[invalid-assignment]
    line = "printf '%s' '" + "A" * 5500 + "' | wc -c | tr -d ' '"
    try:
        with pytest.raises(UnsupportedOnUserlandError) as refused:
            await host.run(line)
        message = str(refused.value)
        assert ("`exec(..., terminal=False)` types into" in message) is escapes, message
        assert "split it" in message
        if escapes:
            result = await host.exec(line, terminal=False)
            assert (result.is_ok, result.output) == (True, "5500")
        else:
            with pytest.raises(UnsupportedOptionError) as no_session:
                await host.exec(line, terminal=False)
            assert no_session.value.option == "terminal"
    finally:
        await host.close()
        await conn.reap()


@pytest.mark.parametrize(
    ("entry", "call"),
    [
        ("run", {}),
        ("exec", {}),
        ("run", {"sudo": True}),
        ("run", {"switched": True}),
        ("exec", {"sudo": True}),
        ("exec", {"expects": [("never-printed", "x\n")]}),
    ],
    ids=["run", "exec", "run-sudo", "run-switched-user", "exec-sudo", "exec-expects"],
)
@pytest.mark.asyncio
async def test_the_advice_is_true_for_the_call_that_receives_it(
    entry, call, monkeypatch, tmp_path
) -> None:
    """On direct ssh ash, only a call ``exec(..., terminal=False)`` would carry is told to use it.

    An elevation, a prompt to answer and a user reached by switching each
    need a terminal, so that ``terminal=False`` would be refused: those calls
    are told to split the command. The elevation's own probe is stood in for;
    the refusal comes before anything it would prepare is used.
    """
    host = _unix(
        creds=[Cred(login="user", password="pass"), Cred(login="app", proxy="su", via="user")]
    )
    host._session_mgr._command_frame = AshFrame()
    conn = _EitherConnection(tmp_path)
    host._connections.ssh = AsyncMock(return_value=conn)  # ty: ignore[invalid-assignment]
    monkeypatch.setattr(host, "_prepare_elevation", AsyncMock())
    monkeypatch.setattr(host, "_prepare_exec_elevation", AsyncMock())
    monkeypatch.setattr(
        host,
        "_elevate",
        lambda cmd, user=None, *, exec_input=None: ElevatedCommand(
            f"sudo -S {cmd}", [("assword", "pw\n")]
        ),
    )
    call = dict(call)
    switched = call.pop("switched", False)
    if switched:
        monkeypatch.setattr(type(host._session_mgr), "ambient_user", property(lambda _s: "app"))
    escapes = not call and not switched
    line = "echo " + "A" * 5500
    try:
        with pytest.raises(UnsupportedOnUserlandError) as refused:
            await getattr(host, entry)(line, **call)
    finally:
        await host.close()
        await conn.reap()
    message = str(refused.value)
    assert (_ADVICE in message) is escapes, message
    assert (_SPLIT in message) is not escapes, message


@pytest.mark.parametrize(
    "beside", [[], [("never-printed", "x\n")]], ids=["alone", "beside-a-prompted-command"]
)
@pytest.mark.asyncio
async def test_a_command_s_advice_is_its_own_inside_a_sequence(beside, tmp_path) -> None:
    """A long command with no prompt is told about ``exec(..., terminal=False)`` wherever it runs.

    On direct ssh ash, alone and in a ``run([...])`` beside a command that
    answers a prompt, it gets the same advice: the advice is decided per
    command from that command's own prompts, never from the sequence's.
    """
    from otto.host.host import ShellCommand

    host = _ash_host("ssh")
    conn = _EitherConnection(tmp_path)
    host._connections.ssh = AsyncMock(return_value=conn)  # ty: ignore[invalid-assignment]
    line = "echo " + "A" * 5500
    cmds = [line] + ([ShellCommand(cmd="true", expects=beside)] if beside else [])
    try:
        with pytest.raises(UnsupportedOnUserlandError) as refused:
            await host.run(cmds)
    finally:
        await host.close()
        await conn.reap()
    message = str(refused.value)
    assert _ADVICE in message, message
    assert _SPLIT not in message, message


# --- An owned line is measured by rendering it ------------------------------------

_START = ExecInput(stdin_eof=True, restore=ExecRestore.START)
_BASE = ExecInput(stdin_eof=True, restore=ExecRestore.BASELINE)
XI = {
    None: None,
    "BASE": _BASE,
    "START": _START,
    "GUARDED": ExecInput(stdin_eof=True, restore=ExecRestore.BASELINE, identity="m1"),
    "CREDENTIAL": ExecInput(stdin_eof=True, restore=ExecRestore.BASELINE, credential=True),
}


def _longest(frame, cmd, xi, owned):
    return max(len(line) for line in _synthetic_lines(frame, cmd, exec_input=XI[xi], owned=owned))


def _ash_mgr():
    return _manager(AshFrame(), term="telnet")[0]


class TestOwnedLinesAreMeasuredRendered:
    @pytest.mark.parametrize("frame", [BashFrame(), AshFrame()])
    @pytest.mark.parametrize(
        ("xi", "today", "owned"), [(None, 52, 174), ("BASE", 165, 283), ("START", 215, 333)]
    )
    def test_the_spec_bytes_for_test_e_are_pinned(self, frame, xi, today, owned):
        assert _command_line_length(frame, "test -e /tmp/x", exec_input=XI[xi]) == today
        assert _command_line_length(frame, "test -e /tmp/x", exec_input=XI[xi], owned=True) == owned

    @pytest.mark.parametrize(("xi", "cost"), [(None, 122), ("BASE", 118), ("START", 118)])
    def test_an_empty_owned_command_costs_122_as_a_run_and_118_as_an_exec(self, xi, cost):
        def first(owned):
            return len(_synthetic_lines(AshFrame(), "", exec_input=XI[xi], owned=owned)[0])

        assert first(True) - first(False) == cost

    @pytest.mark.parametrize("xi", ["BASE", "START"])
    @pytest.mark.parametrize("root", ["/tmp", "/var/lib/" + "a" * 200])
    def test_a_recursive_download_s_listing_fits_an_echoing_console(self, root, xi):
        refuse_if_typed_line_would_be_cut(
            AshFrame(), walk_script(root), echoes=True, exec_input=XI[xi], owned=True
        )

    def test_the_unquoted_chunk_line_is_359_owned(self):
        t = "printf %s  | base64 -d >> /tmp/.otto.abc"
        assert _command_line_length(AshFrame(), t, exec_input=_START, owned=True) == 359

    @pytest.mark.parametrize(("echoes", "ceiling"), [(True, 1022), (False, 4095)])
    @pytest.mark.parametrize("xi", [None, "BASE", "START", "GUARDED", "CREDENTIAL"])
    def test_an_owned_line_at_the_ceiling_passes_and_one_over_is_refused(self, echoes, ceiling, xi):
        base = "echo 'x''x''"
        cmd = base + "y" * (
            ceiling - _command_line_length(AshFrame(), base, exec_input=XI[xi], owned=True)
        )
        assert _longest(AshFrame(), cmd, xi, True) == ceiling

        def refuse(c, owned):
            refuse_if_typed_line_would_be_cut(
                AshFrame(), c, echoes=echoes, exec_input=XI[xi], owned=owned
            )

        refuse(cmd, True)
        with pytest.raises(UnsupportedOnUserlandError):
            refuse(cmd + "y", True)
        refuse(cmd + "y", False)

    def test_the_owned_refusal_figure_is_the_render_derived_one(self):
        cmd = "echo '" + "x" * 1100 + "'"
        with pytest.raises(UnsupportedOnUserlandError) as err:
            refuse_if_typed_line_would_be_cut(AshFrame(), cmd, echoes=True, owned=True)
        framing = _longest(AshFrame(), cmd, None, True) - len(cmd)
        assert framing == 122 + 3 * 2 + 38
        assert f"framing ({framing} characters)" in str(err.value)
        assert f"{1022 - framing} characters is the most" in str(err.value)

    def test_no_owned_sizing_path_reads_a_budget(self, monkeypatch):
        def _boom(*a, **k):
            raise AssertionError("an owned path read a budget")

        monkeypatch.setattr(session_mod, "typed_line_budget", _boom)
        monkeypatch.setattr(SessionManager, "line_budget", _boom)
        monkeypatch.setattr(session_mod, "framed_line_overhead", _boom)
        mgr = _ash_mgr()
        assert mgr.line_room(cmd="x", shared=False, owned=True) is not None
        assert typed_line_room(AshFrame(), "x", echoes=True, owned=True) > 0
        refuse_if_typed_line_would_be_cut(AshFrame(), "x", echoes=True, owned=True)
        # The refusal leg proper: a line over the ceiling computes its framing
        # figure, and must do so by rendering, not by reading a budget.
        with pytest.raises(UnsupportedOnUserlandError):
            refuse_if_typed_line_would_be_cut(
                AshFrame(), "x" * (ASH_ECHOING_LINE_MAX + 1), echoes=True, owned=True
            )

    @pytest.mark.parametrize("shared", [False, True])
    def test_line_room_owned_is_typed_line_room_owned_with_the_sessions_restore(self, shared):
        mgr = _ash_mgr()
        restore = SessionManager._exec_restore_for(shared)
        assert mgr.line_room(cmd="x", shared=shared, owned=True) == typed_line_room(
            mgr._command_frame,
            "x",
            echoes=mgr._measured_echoes(),
            exec_input=ExecInput(stdin_eof=True, restore=restore),
            owned=True,
        )


class TestOwnedChunksFit:
    """A shell transfer's chunk is sized on, and fits, the owned line it is sent as."""

    def test_exec_line_room_asks_for_an_owned_line(self):
        host = _unix()
        seen = []

        def spy(**kw):
            seen.append(kw)
            return 100

        host._session_mgr.line_room = spy  # ty: ignore[invalid-assignment]
        assert host._exec_line_room(user=None, cmd="c") == 100
        assert seen[0]["owned"] is True

    @pytest.mark.parametrize("xi", [_START, _BASE], ids=["START", "BASELINE"])
    @pytest.mark.parametrize("echoes", [True, False])
    def test_a_maximum_owned_chunk_fits_exactly(self, echoes, xi):
        codec = Base64Codec("-d")
        temp = "/tmp/.otto.abc"

        def room(cmd):
            return typed_line_room(AshFrame(), cmd, echoes=echoes, exec_input=xi, owned=True)

        def refuse(cmd):
            refuse_if_typed_line_would_be_cut(
                AshFrame(), cmd, echoes=echoes, exec_input=xi, owned=True
            )

        n = codec._fitted_chunk_bytes(temp, room)
        refuse(codec._chunk_command(base64.b64encode(b"A" * n).decode(), ">>", temp))
        over = codec._chunk_command(base64.b64encode(b"A" * (n + 3)).decode(), ">>", temp)
        with pytest.raises(UnsupportedOnUserlandError):
            refuse(over)

    @pytest.mark.parametrize(
        ("echoes", "xi", "n", "chunks"),
        [
            (True, _START, 495, 133),
            (True, _BASE, 534, 123),
            (False, _START, 2802, 24),
            (False, _BASE, 2838, 24),
        ],
        ids=["echo-START", "echo-BASELINE", "quiet-START", "quiet-BASELINE"],
    )
    def test_the_64k_chunk_counts_are_pinned(self, echoes, xi, n, chunks):
        def room(cmd):
            return typed_line_room(AshFrame(), cmd, echoes=echoes, exec_input=xi, owned=True)

        got = Base64Codec("-d")._fitted_chunk_bytes("/tmp/.otto.abc", room)
        assert (got, -(-65536 // got)) == (n, chunks)


def test_a_credential_too_long_for_the_terminal_is_in_no_frame_of_the_refusal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The traceback keeps the locals of every frame, and a log can print them."""
    from pydantic import SecretStr

    password = "pw-" + uuid4().hex * 400

    class _Terminal(session_mod.LocalSession):
        def __init__(self) -> None:
            pass

        reads_a_terminal = True  # ty: ignore[invalid-assignment]
        echoes = False  # ty: ignore[invalid-assignment]
        _frame = None

    monkeypatch.setattr(userland, "refuse_if_gapped", _always_refuse)
    monkeypatch.setattr(session_mod, "refuse_if_gapped", _always_refuse)
    with pytest.raises(UnsupportedOnUserlandError) as refused:
        session_mod.refuse_if_local_terminal_would_cut(
            _Terminal(), SecretStr(password), host="here"
        )
    assert password not in str(refused.value)
    frames = 0
    for frame, _line in traceback.walk_tb(refused.tb.tb_next):  # past this test, which has it
        frames += 1
        for name, value in frame.f_locals.items():
            if not isinstance(value, SecretStr):  # whose repr hides it
                assert password not in repr(value), name
    assert frames > 1


def _always_refuse(record: str, *, host: str, attempted: str) -> None:
    raise UnsupportedOnUserlandError(f"{record} on {host}: {attempted}")
