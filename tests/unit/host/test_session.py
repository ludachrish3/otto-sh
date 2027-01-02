"""
Unit tests for ShellSession — sentinel wrapping, output parsing,
expect handling, and timeout recovery.

These tests use a concrete MockSession subclass that reads/writes
to in-memory asyncio streams, avoiding any real SSH or telnet connections.
"""

import asyncio
import inspect
import os
import re
import signal
import subprocess
import time
from unittest.mock import AsyncMock, MagicMock, patch

import asyncssh
import pytest
import pytest_asyncio
from pydantic import SecretStr

from otto.cancel_safe import result_within
from otto.errors import OttoError
from otto.host import login_proxy
from otto.host.command_frame import (
    RECOVER_SUFFIX,
    BashFrame,
    CommandFrame,
    RawFrame,
    SessionMarkers,
    ZephyrFrame,
    ZephyrSerialFrame,
)
from otto.host.local_host import LocalHost
from otto.host.output_codec import PatternReader
from otto.host.secret_wire import reveal
from otto.host.session import (
    INIT_TIMEOUT_ENV_VAR,
    HostSession,
    LocalSession,
    SessionManager,
    ShellSession,
    SshSession,
    _PatternReaderTransport,
    resolve_init_timeout,
)
from otto.testing import EXACT_OUTPUT_CASES, OutputCase
from otto.utils import Status, wait_for_async
from tests._ambient_env import AMBIENT_OPT_INS
from tests._fixtures.clock import LONG_DEADLINE, stepped_loop_clock
from tests._fixtures.fake_shell import ShellModel, probe_marker
from tests._fixtures.loopback_servers import DEVICE_PASSWORD, Offered, ssh_server, telnet_host
from tests.unit.host._session_feed import (
    FeedAfterWriteMixin,
    handshake_reply,
    identity_handshake_reply,
    run_cmd_expired_after,
    running_at,
    scripted_shell,
    zephyr_handshake_reply,
)
from tests.unit.host._sessions import host_session, session_manager


class MockSession(FeedAfterWriteMixin, _PatternReaderTransport, ShellSession):
    """Concrete ShellSession backed by in-memory asyncio streams for testing."""

    def __init__(
        self, command_frame: CommandFrame | None = None, shell_history: bool = True
    ) -> None:
        super().__init__(command_frame=command_frame, shell_history=shell_history)
        # Streams simulating the shell's stdin/stdout
        self._in_reader: asyncio.StreamReader | None = None
        self._in_writer: asyncio.StreamWriter | None = None
        self._out_reader: asyncio.StreamReader | None = None
        self._out_writer: asyncio.StreamWriter | None = None
        # Captures everything written to stdin (for assertions)
        self.written: list[str] = []
        # Set by feed_connection_lost(); consumed (and cleared) by the next
        # read_transport_until wakeup, mirroring how feed_eof() drives the
        # IncompleteReadError branch below.
        self._connection_lost_pending = False
        # Set by feed_write_broken_pipe(); consumed (and cleared) by the next
        # write_transport() call, simulating the idle-death-then-write shape (see
        # feed_write_broken_pipe's docstring).
        self._write_broken_pipe_pending = False

    async def open_transport(self) -> None:
        # Create paired streams: what the session writes to "stdin" can be read
        # by the test, and what the test writes to "stdout" can be read by the session.
        self._out_reader = out_reader = asyncio.StreamReader()

        async def read_byte() -> bytes:
            # One byte per read, so a multi-byte character and every marker
            # arrive split; the product's reader does the decoding and the
            # search, so a long line costs what it costs in production.
            chunk = await out_reader.read(1)
            if self._connection_lost_pending:
                self._connection_lost_pending = False
                raise asyncssh.ConnectionLost("connection lost")
            return chunk

        self._reader = PatternReader(read_byte)
        # No real writer needed — we feed data directly into the StreamReader

    async def write_transport(self, data: str) -> None:
        if self._write_broken_pipe_pending:
            self._write_broken_pipe_pending = False
            raise BrokenPipeError("Channel not open for sending")
        self.written.append(reveal(data))  # what the transport writes

    async def read_transport_until(self, pattern: re.Pattern[str]) -> str:
        return await self._reader.read_transport_until(pattern)

    async def close(self) -> None:
        self._alive = False
        self._initialized = False

    def _connection_lost_errors(self) -> list[type[BaseException]]:
        """MockSession stands in for any transport, including SSH's — its own
        ``feed_connection_lost()`` raises a real ``asyncssh.ConnectionLost``
        (see that method's docstring) to simulate asyncssh's keepalive giving
        up. Overriding here, the same way :class:`~otto.host.session.SshSession`
        does in production, keeps that simulation caught after the base
        session's four choke points stopped naming asyncssh themselves (spec
        2026-09-26 §5.1) — without this override, the tests exercising
        ``feed_connection_lost()`` would see a raw traceback instead of the
        truthful, already-rendered result they assert on.
        """
        return [*super()._connection_lost_errors(), asyncssh.ConnectionLost]

    def feed(self, data: str) -> None:
        """Feed data into the session's stdout (simulates shell output)."""
        assert self._out_reader is not None
        self._out_reader.feed_data(data.encode())

    def feed_eof(self) -> None:
        """Signal EOF on the session's stdout (simulates shell death)."""
        assert self._out_reader is not None
        self._out_reader.feed_eof()

    def feed_connection_lost(self) -> None:
        """Simulate asyncssh's keepalive giving up on a dead peer mid-read.

        A real dropped-transport failure (asyncssh.ConnectionLost) doesn't
        arrive as a clean EOF on the stream the way feed_eof() does — it's
        raised out of the underlying read call instead. Feed one byte to
        wake the pending `_out_reader.read(1)`, and read_transport_until
        raises ConnectionLost as soon as it observes the pending flag,
        before treating that byte as content.
        """
        assert self._out_reader is not None
        self._connection_lost_pending = True
        self._out_reader.feed_data(b" ")

    def feed_write_broken_pipe(self) -> None:
        """Simulate the idle-death-then-write shape: the remote already died
        while nothing was in flight (a docker daemon restart killing the
        container between two separate commands, e.g.), so no read ever
        observed it — the death is discovered on the NEXT write instead,
        mirroring asyncssh's ``SSHClientChannel.write()`` raising a bare
        ``BrokenPipeError('Channel not open for sending')`` synchronously
        once ``_send_state != 'open'``. A different shape from feed_eof()'s
        IncompleteReadError and feed_connection_lost()'s ConnectionLost
        (both discovered mid-*read*), but the same class of event: the
        transport is gone."""
        self._write_broken_pipe_pending = True


@pytest_asyncio.fixture
async def session() -> MockSession:
    """Create and initialize a MockSession."""
    s = MockSession()
    await s.open_transport()

    async def init_handshake():
        await s._ensure_initialized()

    feed_task = asyncio.create_task(s.feed_after_write(identity_handshake_reply(s._ready_marker)))
    task = asyncio.create_task(init_handshake())
    await task
    await feed_task
    s.written.clear()
    return s


def _probes_recovery(session: ShellSession, written: str) -> bool:
    """Whether *written* is the session's recovery probe (an anchored line naming its marker)."""
    return probe_marker(written) == session._recover_marker


# ---------------------------------------------------------------------------
# Basic run_cmd
# ---------------------------------------------------------------------------


class TestRunCmd:
    @pytest.mark.asyncio
    async def test_basic_command_output_and_retcode(self, session: MockSession):
        feed_task = asyncio.create_task(
            session.feed_after_write(
                f"{session._begin_marker}\nhello world\n{session._end_marker_prefix}0__\n"
            )
        )
        result = await session.run_cmd(cmd="echo hello world")
        await feed_task

        assert result.command == "echo hello world"
        assert result.output == "hello world"
        assert result.status == Status.Success
        assert result.retcode == 0

    @pytest.mark.asyncio
    async def test_nonzero_retcode_returns_failed(self, session: MockSession):
        feed_task = asyncio.create_task(
            session.feed_after_write(
                f"{session._begin_marker}\ncommand not found\n{session._end_marker_prefix}127__\n"
            )
        )
        result = await session.run_cmd(cmd="badcmd")
        await feed_task

        assert result.status == Status.Failed
        assert result.retcode == 127
        assert "command not found" in result.output

    @pytest.mark.asyncio
    async def test_empty_output_command(self, session: MockSession):
        feed_task = asyncio.create_task(
            session.feed_after_write(f"{session._begin_marker}\n{session._end_marker_prefix}0__\n")
        )
        result = await session.run_cmd(cmd="cd /tmp")
        await feed_task

        assert result.output == ""
        assert result.retcode == 0

    @pytest.mark.asyncio
    async def test_multiline_output(self, session: MockSession):
        feed_task = asyncio.create_task(
            session.feed_after_write(
                f"{session._begin_marker}\nline1\nline2\nline3\n{session._end_marker_prefix}0__\n"
            )
        )
        result = await session.run_cmd(cmd="seq 1 3")
        await feed_task

        assert result.output == "line1\nline2\nline3"
        assert result.retcode == 0

    @pytest.mark.asyncio
    async def test_prompt_noise_before_begin_marker_stripped(self, session: MockSession):
        feed_task = asyncio.create_task(
            session.feed_after_write(
                f"$ {session._begin_marker}\nhello\n{session._end_marker_prefix}0__\n"
            )
        )
        result = await session.run_cmd(cmd="echo hello")
        await feed_task

        assert result.output == "hello"

    @pytest.mark.asyncio
    async def test_sentinel_wrapping_sent_to_stdin(self, session: MockSession):
        feed_task = asyncio.create_task(
            session.feed_after_write(f"{session._begin_marker}\n{session._end_marker_prefix}0__\n")
        )
        await session.run_cmd(cmd="ls")
        await feed_task

        # Verify the command was sentinel-wrapped
        cmd_write = session.written[0]
        assert session._begin_marker in cmd_write
        assert "ls" in cmd_write
        assert session._end_marker_prefix in cmd_write
        assert "$?__" in cmd_write


# ---------------------------------------------------------------------------
# Expects
# ---------------------------------------------------------------------------


class TestExpects:
    @pytest.mark.asyncio
    async def test_expect_auto_responds(self, session: MockSession):
        # One command, two chunks: the prompt, then the output that follows the
        # auto-response. The read loop consumes a byte at a time, so the second
        # chunk is picked up only after the prompt has matched and the response
        # has been written.
        feed_task = asyncio.create_task(
            session.feed_after_write(
                f"{session._begin_marker}\nPassword:",
                f"\ninstalled ok\n{session._end_marker_prefix}0__\n",
            )
        )
        result = await session.run_cmd(
            cmd="sudo apt install nginx",
            expects=[(r"Password:", "secret\n")],
        )
        await feed_task

        assert result.status == Status.Success
        assert "secret\n" in session.written  # response was sent

    @pytest.mark.asyncio
    async def test_multiple_expects(self, session: MockSession):
        feed_task = asyncio.create_task(
            session.feed_after_write(
                f"{session._begin_marker}\nPassword:",
                "\n[Y/n]",
                f"\ndone\n{session._end_marker_prefix}0__\n",
            )
        )
        result = await session.run_cmd(
            cmd="sudo apt install nginx",
            expects=[
                (r"Password:", "secret\n"),
                (r"\[Y/n\]", "Y\n"),
            ],
        )
        await feed_task

        assert result.status == Status.Success
        assert "secret\n" in session.written
        assert "Y\n" in session.written

    @pytest.mark.asyncio
    async def test_unused_expect_pattern_ignored(self, session: MockSession):
        """If an expect pattern never appears, the sentinel matches normally."""

        feed_task = asyncio.create_task(
            session.feed_after_write(
                f"{session._begin_marker}\nok\n{session._end_marker_prefix}0__\n"
            )
        )
        result = await session.run_cmd(
            cmd="echo ok",
            expects=[(r"Password:", "secret\n")],
        )
        await feed_task

        assert result.status == Status.Success
        assert result.output == "ok"
        # The password response should NOT have been sent
        assert "secret\n" not in session.written

    @pytest.mark.asyncio
    async def test_compiled_regex_expect(self, session: MockSession):
        feed_task = asyncio.create_task(
            session.feed_after_write(
                f"{session._begin_marker}\npassword for admin:",
                f"\nok\n{session._end_marker_prefix}0__\n",
            )
        )
        result = await session.run_cmd(
            cmd="sudo ls",
            expects=[(re.compile(r"password for \w+:"), "pw\n")],
        )
        await feed_task

        assert result.status == Status.Success
        assert "pw\n" in session.written


# ---------------------------------------------------------------------------
# Timeout and recovery
# ---------------------------------------------------------------------------


class TestTimeout:
    @pytest.mark.asyncio
    async def test_early_command_exit_interrupts_pending_milestone(self):
        session = await scripted_shell(replies={"done": ("ok", 0)})
        pending = asyncio.create_task(asyncio.Event().wait())
        with pytest.raises(AssertionError, match="ended before its milestones"):
            await result_within(run_cmd_expired_after(session, pending, cmd="done"), LONG_DEADLINE)
        assert pending.cancelled()

    @pytest.mark.asyncio
    async def test_timeout_returns_error_status(self):
        # BEGIN lands, never END — the command hangs. The shell answers the
        # recovery probe once it is written (after the Ctrl+C), so the answer
        # can never arrive before the timeout and be taken as the command's.
        session = await scripted_shell(hang=frozenset({"sleep 999"}))

        result = await run_cmd_expired_after(session, session.began.wait(), cmd="sleep 999")

        assert result.status == Status.Error
        assert result.retcode == -1
        assert "timed out" in result.output

    @pytest.mark.asyncio
    async def test_session_stays_alive_after_recovered_timeout(self):
        # Timeout + successful recovery: BEGIN lands, then nothing until the probe.
        session = await scripted_shell(hang=frozenset({"sleep 999"}))

        await run_cmd_expired_after(session, session.began.wait(), cmd="sleep 999")

        assert session.probe_sent.is_set()
        assert session.alive

    @pytest.mark.asyncio
    async def test_connection_lost_during_recovery_still_returns_result(
        self, session: MockSession, monkeypatch: pytest.MonkeyPatch
    ):
        """A transport death during POST-TIMEOUT recovery must not escape either.

        run_cmd's own ``except asyncio.TimeoutError`` handler calls
        ``_recover_session()``, and an exception raised inside a handler body
        escapes the whole try/except — the sibling ``ConnectionLost`` clause
        never sees it. So the catch has to live at ``_confirm_recovered``, the
        choke point every recovery path funnels through. Without it, a command
        whose timeout is shorter than the peer's keepalive give-up window
        (exactly what a blackholed connection produces) hands the user a raw
        ``asyncssh.ConnectionLost`` traceback instead of the timeout result.

        Deterministic by construction: the first read hangs so the command
        times out, and the recovery probe's read is the one that dies — no
        sleep-race between feeding output and the recovery window opening.
        """
        calls = 0

        async def reads(*, pattern: re.Pattern[str]) -> str:
            nonlocal calls
            calls += 1
            if calls == 1:
                await asyncio.sleep(3600)  # hang the command -> run_cmd times out
                raise AssertionError("unreachable: the hang is cancelled by wait_for")
            raise asyncssh.ConnectionLost("keepalive gave up during recovery")

        monkeypatch.setattr(session, "read_transport_until", reads)

        result = await session.run_cmd(cmd="sleep 999", timeout=0.05)

        assert calls >= 2, "recovery never probed -- test no longer exercises the recovery path"
        assert result.status == Status.Error
        assert result.timed_out is True
        assert "timed out" in result.output.lower()
        # The dead transport is still recorded, so the session isn't reused.
        assert not session.alive

    @pytest.mark.asyncio
    async def test_recovery_entry_write_broken_pipe_returns_truthful_result(
        self, session: MockSession
    ):
        """I2: ``_recover_session``'s OWN entry write (Ctrl+C, sent before
        ``_confirm_recovered`` ever runs) is a choke point of its own. A
        dead-but-idle channel can raise ``BrokenPipeError`` right there --
        mirroring the ``ConnectionLost``-during-recovery case above, an
        exception raised inside run_cmd's ``except asyncio.TimeoutError:``
        handler body is invisible to the sibling ``except
        (asyncio.IncompleteReadError, asyncssh.ConnectionLost,
        BrokenPipeError)`` clause on the SAME try (sibling-handler
        blindness) -- so without a guard at the entry write itself, this
        raises a raw traceback instead of the timeout's truthful
        CommandResult.

        Deterministic by construction: the broken-pipe flag is armed only
        after the begin marker lands (so it can't fire on the initial framed
        command write, already sent by then) and is consumed by the very
        next ``write_transport()`` call -- recovery's Ctrl+C entry write, once the
        command times out."""
        # Never feed the END marker -- the command hangs, forcing recovery.
        # ``then`` arms broken-pipe once BEGIN has landed, for recovery's
        # entry write.
        simulate_task = asyncio.create_task(
            session.feed_after_write(
                f"{session._begin_marker}\n", then=session.feed_write_broken_pipe
            )
        )

        # The timeout is expired only once the trap is armed, so the entry
        # write is the one that breaks however late the loop runs the feeder.
        result = await run_cmd_expired_after(session, simulate_task, cmd="sleep 999")

        assert result.status == Status.Error
        assert result.retcode == -1
        assert result.timed_out is True
        assert "timed out" in result.output
        assert not session.alive

    @pytest.mark.asyncio
    async def test_ensure_ready_preflight_recovery_write_broken_pipe(self, session: MockSession):
        """The other ``_recover_session`` call site: ``_ensure_ready``'s
        pre-flight recovery (``_needs_recovery=True`` after an external
        cancellation, session.py:222) drives the exact same
        ``_recover_session`` as the post-timeout leg above, so the same
        entry-write guard covers it for free -- proven directly rather than
        assumed."""
        session._needs_recovery = True
        session.feed_write_broken_pipe()

        await session._ensure_ready()

        assert not session.alive

    @pytest.mark.asyncio
    async def test_recovery_fails_when_parked_in_repl(self, session: MockSession):
        """A session parked in a REPL echoes the probe's literal `$?`, never the
        digit form — recovery must report failure (I-3), not a false positive."""

        feed_task = asyncio.create_task(
            session.feed_after_write(f"{session._begin_marker}\n")  # command hangs, no END
        )

        async def echo_probe_literally():
            # Mimic a REPL parroting the probe command back verbatim (literal
            # $?), ordered on RECOVERY'S OWN PROBE WRITE — not a wall-clock
            # sleep into the 0.3s recovery window. The old sleep(0.15) was
            # review §3.3's headline: if the echo missed the window (or never
            # ran), recovery timed out and `not session.alive` was IDENTICAL
            # to the asserted outcome — observationally indistinguishable
            # from the no-feed sibling below, so "a literal $? echo must be
            # rejected" was never necessarily exercised. Waiting for the
            # recover marker to appear in `written` guarantees the parrot
            # lands inside the recovery read; expiry names the failed
            # premise (recovery never probed) instead of passing vacuously.
            # The parrot is the probe line exactly as it was typed.
            await wait_for_async(
                lambda: any(_probes_recovery(session, w) for w in session.written),
                5.0,
                interval=0.005,
                on_timeout="recovery never wrote its probe — REPL-parrot premise failed",
            )
            session.feed(next(w for w in session.written if _probes_recovery(session, w)))

        repl_task = asyncio.create_task(echo_probe_literally())

        # No _RECOVERY_TIMEOUT patch: the module-global rebind was INERT all
        # along (the default binds at def time — opus W16 review, minor 5),
        # so recovery has always run at the real 5s deadline here. The
        # parrot is write-ordered above, so no window arithmetic matters.
        result = await session.run_cmd(cmd="mysql", timeout=0.1)
        await feed_task
        await repl_task

        assert result.status == Status.Error
        # The premise wait above proved the probe was written and the parrot
        # fed after it; the drained reader buffer proves recovery CONSUMED
        # the parrot bytes (fed-but-unread would reopen the old vacuity).
        # StreamReader._buffer is CPython-private — a rename fails loudly by
        # name, the acceptable failure mode for a test-double internal.
        assert any(_probes_recovery(session, w) for w in session.written)
        assert session._out_reader is not None
        assert not session._out_reader._buffer, (
            "parrot bytes were fed but never consumed by the recovery read"
        )
        assert not session.alive  # literal-$? echo never matched -> dead, no false "recovered"

    @pytest.mark.asyncio
    async def test_session_dies_if_recovery_fails(
        self, session: MockSession, monkeypatch: pytest.MonkeyPatch
    ):
        # Nothing after BEGIN — recovery will also time out.
        feed_task = asyncio.create_task(session.feed_after_write(f"{session._begin_marker}\n"))

        import otto.host.session as session_mod

        monkeypatch.setattr(session_mod, "_RECOVERY_TIMEOUT", 0.1)
        result = await session.run_cmd(cmd="sleep 999", timeout=0.1)
        await feed_task

        assert result.status == Status.Error
        assert not session.alive

    @pytest.mark.serial_timing
    @pytest.mark.asyncio
    async def test_recovery_timeout_rebind_is_live(
        self, session: MockSession, monkeypatch: pytest.MonkeyPatch
    ):
        """A monkeypatched ``_RECOVERY_TIMEOUT`` must actually bound the wait.

        The recovery deadline used to be a def-time parameter default, which
        froze the ship value into the signature — every test rebind of the
        module attribute was silently inert and each timeout test paid the
        full 5 s recovery window without noticing.  The wall-clock bound here
        is the guard: if the rebind goes inert again, recovery waits ~5 s and
        this fails.  serial_timing: load can counterfeit the slow (inert)
        path, so this only runs in the -n0 lane.
        """
        import otto.host.session as session_mod

        monkeypatch.setattr(session_mod, "_RECOVERY_TIMEOUT", 0.05)
        feed_task = asyncio.create_task(session.feed_after_write(f"{session._begin_marker}\n"))
        start = time.monotonic()
        result = await session.run_cmd(cmd="sleep 999", timeout=0.1)
        elapsed = time.monotonic() - start
        await feed_task

        assert result.status == Status.Error
        assert not session.alive
        assert elapsed < 2.0, (
            f"recovery took {elapsed:.2f}s with _RECOVERY_TIMEOUT=0.05 — "
            "the module rebind is inert again (def-time default regression)"
        )


# ---------------------------------------------------------------------------
# Zephyr-dialect recovery through confirm_live (hostless)
# ---------------------------------------------------------------------------


class TestZephyrRecovery:
    """Post-timeout recovery on the Zephyr dialect, driven through ``confirm_live``.

    Embedded hosts run on ``TelnetSession`` with a ``ZephyrFrame`` and inherit the
    base ``ShellSession._recover_session``, so recovery drives ``confirm_live`` with
    the Zephyr frame's probe: the bare ``{recover}`` token (no ``$?`` — an embedded
    shell is never parked in a nested REPL, so it keeps the bare-token confirmation
    and gains only the resend-until-deadline robustness). These hostless tests drive
    the real recovery method with a ``ZephyrFrame``/``ZephyrSerialFrame`` mock,
    closing the gap between the frame-level unit tests (probe/pattern in isolation)
    and the live Zephyr bed — no bed required.
    """

    async def _init_session(self, frame_cls: type[CommandFrame]) -> MockSession:
        """A ``MockSession`` framed by ``frame_cls`` and past its readiness handshake."""
        session = MockSession(command_frame=frame_cls())
        await session.open_transport()
        feed_task = asyncio.create_task(
            session.feed_after_write(zephyr_handshake_reply(session._ready_marker))
        )
        init_task = asyncio.create_task(session._ensure_initialized())
        await init_task
        await feed_task
        session.written.clear()
        return session

    @pytest.mark.parametrize("frame_cls", [ZephyrFrame, ZephyrSerialFrame])
    @pytest.mark.asyncio
    async def test_recovery_confirms_on_bare_token(self, frame_cls: type[CommandFrame]) -> None:
        """A hung command is interrupted; the shell answers the probe with the bare
        ``{recover}`` token (Zephyr rejects it as an unknown command and echoes it
        back as OUTPUT) — recovery confirms and the session stays alive."""
        # The shell answers the probe once it is written, after the Ctrl+C,
        # so the answer can never land before the timeout.
        session = await scripted_shell(frame=frame_cls(), hang=frozenset({"some-cmd"}))

        result = await run_cmd_expired_after(session, session.began.wait(), cmd="some-cmd")

        assert result.status == Status.Error  # the command itself timed out
        assert session.probe_sent.is_set()
        assert session.alive  # ...but the shell recovered via the bare-token probe

    @pytest.mark.parametrize("frame_cls", [ZephyrFrame, ZephyrSerialFrame])
    @pytest.mark.asyncio
    async def test_recovery_marks_dead_when_unanswered(
        self, frame_cls: type[CommandFrame], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """If the probe is never answered, ``confirm_live`` exhausts its deadline and
        the session is marked dead (no false positive)."""
        session = await self._init_session(frame_cls)

        feed_task = asyncio.create_task(session.feed_after_write(f"{session._begin_marker}\n"))

        import otto.host.session as session_mod

        monkeypatch.setattr(session_mod, "_RECOVERY_TIMEOUT", 0.2)
        result = await session.run_cmd(cmd="some-cmd", timeout=0.1)
        await feed_task

        assert result.status == Status.Error
        assert not session.alive


# ---------------------------------------------------------------------------
# Send / Expect (raw)  # noqa: ERA001 — section divider comment
# ---------------------------------------------------------------------------


class TestSendExpect:
    @pytest.mark.asyncio
    async def test_send_writes_to_stdin(self, session: MockSession):
        await session.send("hello\n")
        assert "hello\n" in session.written

    @pytest.mark.asyncio
    async def test_expect_returns_matched_data(self, session: MockSession):
        # UNSOLICITED: expect() only reads — nothing is ever written — so the
        # feed_after_write premise doesn't hold here.
        async def simulate():
            await asyncio.sleep(0.01)
            session.feed("Welcome to Python 3.10\n>>> ")

        feed_task = asyncio.create_task(simulate())
        data = await session.expect(r">>> ")
        await feed_task
        assert ">>> " in data
        assert "Welcome to Python" in data

    @pytest.mark.asyncio
    async def test_expect_timeout_raises(self, session: MockSession):
        # Don't feed any data — expect will timeout
        with pytest.raises(asyncio.TimeoutError):
            await session.expect(r">>> ", timeout=0.1)

    @pytest.mark.asyncio
    async def test_expect_eof_marks_session_dead(self, session: MockSession):
        # UNSOLICITED: EOF into an idle, read-only expect() — no write to order
        # against.
        async def simulate():
            await asyncio.sleep(0.01)
            session.feed_eof()

        feed_task = asyncio.create_task(simulate())
        with pytest.raises(asyncio.IncompleteReadError):
            await session.expect(r">>> ", timeout=1.0)
        await feed_task

        assert not session.alive

    @pytest.mark.asyncio
    async def test_expect_connection_lost_marks_session_dead(self, session: MockSession):
        """A dropped transport (asyncssh keepalive giving up) is the same class
        of event as EOF: mark the session dead. expect() has no CommandResult
        to encode failure into, so — mirroring the EOF branch immediately
        above — it re-raises rather than swallowing the error."""

        # UNSOLICITED: same as the EOF twin above — expect() never writes.
        async def simulate():
            await asyncio.sleep(0.01)
            session.feed_connection_lost()

        feed_task = asyncio.create_task(simulate())
        with pytest.raises(asyncssh.ConnectionLost):
            await session.expect(r">>> ", timeout=1.0)
        await feed_task

        assert not session.alive


# ---------------------------------------------------------------------------
# Session initialization
# ---------------------------------------------------------------------------


def test_shell_session_current_user_defaults_empty():
    """A freshly constructed shell session has no tracked user yet."""
    s = MockSession()
    assert s.current_user == ""


class TestShellHistorySuppression:
    """History suppression rides the readiness handshake (session layer)."""

    @staticmethod
    async def _first_probe(**kwargs) -> tuple[MockSession, str]:
        """Drive a MockSession through its handshake; return it and what it wrote."""
        s = MockSession(**kwargs)
        await s.open_transport()
        feed_task = asyncio.create_task(
            s.feed_after_write(handshake_reply(s._frame, s._ready_marker))
        )
        task = asyncio.create_task(s._ensure_initialized())
        await task
        await feed_task
        return s, s.written[0]

    @pytest.mark.asyncio
    async def test_default_session_leaves_history_alone(self):
        # The internal default is "history is recorded", so every caller that
        # doesn't opt in — LocalHost, DockerContainerHost, EmbeddedHost, and
        # tests building sessions directly — behaves exactly as before.
        _, probe = await self._first_probe()
        assert "HISTFILE" not in probe

    @pytest.mark.asyncio
    async def test_suppressed_session_neutralizes_histfile_before_probing(self):
        s, probe = await self._first_probe(shell_history=False)
        assert "HISTFILE=/dev/null" in probe
        assert probe.index("HISTFILE=/dev/null") < probe.index("stty -echo")
        assert probe_marker(probe) == s._ready_marker

    @pytest.mark.asyncio
    async def test_suppression_costs_no_extra_round_trip(self):
        # It must ride the EXISTING handshake line rather than being written as
        # a command of its own — one line, still ending in the READY probe.
        s, probe = await self._first_probe(shell_history=False)
        assert probe.count("\n") == 1
        assert probe_marker(probe) == s._ready_marker

    @pytest.mark.asyncio
    async def test_suppression_preserves_the_echo_silencing(self):
        # stty -echo is what keeps the probe text out of the read stream; the
        # prefix must not displace it.
        _, probe = await self._first_probe(shell_history=False)
        assert "2>/dev/null stty -echo" in probe

    @pytest.mark.asyncio
    async def test_zephyr_session_unaffected_even_when_suppressed(self):
        # The frame's empty quiet_history() is the exclusion mechanism, so a
        # non-unix dialect stays byte-identical with suppression requested.
        s, probe = await self._first_probe(command_frame=ZephyrFrame(), shell_history=False)
        assert "HISTFILE" not in probe
        assert probe == ZephyrFrame().handshake(s._markers)


class TestSessionInit:
    @pytest.mark.asyncio
    async def test_init_sends_stty_and_ready_marker(self):
        s = MockSession()
        await s.open_transport()

        async def init():
            await s._ensure_initialized()

        # The ready-marker response is fed once the handshake write lands.
        feed_task = asyncio.create_task(
            s.feed_after_write(identity_handshake_reply(s._ready_marker))
        )
        task = asyncio.create_task(init())
        await task
        await feed_task

        # Verify stty -echo and ready marker were sent — and that the
        # handshake took exactly one write to do it.
        assert len(s.written) == 1
        assert "stty -echo" in s.written[0]
        # READY is typed split across a variable; the shell prints it whole.
        assert probe_marker(s.written[0]) == s._ready_marker

        assert s.alive
        assert s._initialized

    @pytest.mark.asyncio
    async def test_init_is_idempotent(self, session: MockSession):
        session.written.clear()
        await session._ensure_initialized()
        # Should not send any additional init commands
        assert len(session.written) == 0


# ---------------------------------------------------------------------------
# Session death and run_cmd error handling
# ---------------------------------------------------------------------------


class TestSessionDeath:
    @pytest.mark.asyncio
    async def test_eof_during_run_cmd_returns_error(self, session: MockSession):
        # EOF is the event, so it rides ``then`` — same write-ordering, no
        # content chunk.
        feed_task = asyncio.create_task(session.feed_after_write(then=session.feed_eof))
        result = await session.run_cmd(cmd="echo hello")
        await feed_task

        assert result.status == Status.Error
        assert not session.alive

    @pytest.mark.asyncio
    async def test_connection_lost_during_run_cmd_returns_error(self, session: MockSession):
        """A lost SSH transport (asyncssh.ConnectionLost — e.g. its keepalive
        giving up on a dead peer) must not surface as a raw traceback: it's
        the same class of event as EOF above (the transport is gone), so it
        gets the same treatment — mark the session dead and hand back a
        truthful CommandResult the CLI already knows how to render."""
        feed_task = asyncio.create_task(session.feed_after_write(then=session.feed_connection_lost))
        result = await session.run_cmd(cmd="echo hello")
        await feed_task

        assert result.status == Status.Error
        assert result.retcode == -1
        assert "connection lost" in result.output.lower()
        assert not session.alive

    @pytest.mark.asyncio
    async def test_write_broken_pipe_during_run_cmd_returns_error(self, session: MockSession):
        """A session that dies *idle* — the remote goes away with nothing in
        flight (e.g. a docker daemon restart killing the container between
        two separate commands, chaos spec Plan 5 Task 6) — is discovered on
        the NEXT write rather than a read: asyncssh's
        ``SSHClientChannel.write()`` raises a bare
        ``BrokenPipeError('Channel not open for sending')`` synchronously,
        a different shape from the EOF/ConnectionLost cases above (both
        discovered mid-*read*). Same contract regardless of shape: never a
        raw traceback, always a truthful CommandResult, and the session
        marked dead so the next call rebuilds — that SessionManager-level
        rebuild-after-death behavior is already proven independent of *why*
        the session died by
        ``test_ensure_default_session_recreation_race``
        (tests/unit/host/test_session_concurrency.py), so it is cited here
        rather than duplicated."""
        session.feed_write_broken_pipe()
        result = await session.run_cmd(cmd="echo hello")

        assert result.status == Status.Error
        assert result.retcode == -1
        assert "broken pipe" in result.output.lower()
        assert not session.alive

    @pytest.mark.asyncio
    async def test_dead_session_raises_on_send(self, session: MockSession):
        session._alive = False
        with pytest.raises(RuntimeError, match="not alive"):
            await session.send("hello\n")

    @pytest.mark.asyncio
    async def test_dead_session_raises_on_expect(self, session: MockSession):
        session._alive = False
        with pytest.raises(RuntimeError, match="not alive"):
            await session.expect(r">>>")


# ---------------------------------------------------------------------------
# LocalSession — real bash subprocess
# ---------------------------------------------------------------------------


class TestLocalSession:
    @pytest_asyncio.fixture
    async def local_session(self):
        s = LocalSession()
        yield s
        await s.close()

    @pytest.mark.asyncio
    async def test_run_echo_command(self, local_session: LocalSession):
        result = await local_session.run_cmd(cmd="echo hello_otto")
        assert result.status == Status.Success
        assert "hello_otto" in result.output
        assert result.retcode == 0

    @pytest.mark.asyncio
    async def test_nonzero_exit_code(self, local_session: LocalSession):
        result = await local_session.run_cmd(cmd="false")
        assert result.status == Status.Failed
        assert result.retcode == 1

    @pytest.mark.asyncio
    async def test_state_persists_between_commands(self, local_session: LocalSession):
        await local_session.run_cmd(cmd="cd /tmp")
        result = await local_session.run_cmd(cmd="pwd")
        assert result.status == Status.Success
        assert result.output == "/tmp"

    @pytest.mark.asyncio
    async def test_env_var_persists(self, local_session: LocalSession):
        await local_session.run_cmd(cmd="export OTTO_SESSION_TEST=abc123")
        result = await local_session.run_cmd(cmd="echo $OTTO_SESSION_TEST")
        assert "abc123" in result.output

    @pytest.mark.asyncio
    async def test_multiline_output(self, local_session: LocalSession):
        result = await local_session.run_cmd(cmd="echo line1; echo line2; echo line3")
        assert result.status == Status.Success
        assert result.output == "line1\nline2\nline3"

    @pytest.mark.asyncio
    async def test_timeout_recovery(self, local_session: LocalSession):
        result = await local_session.run_cmd(cmd="sleep 999", timeout=0.1)
        assert result.status == Status.Error
        assert "timed out" in result.output

        # Session should recover
        result = await local_session.run_cmd(cmd="echo recovered")
        assert result.status == Status.Success
        assert "recovered" in result.output

    @pytest.mark.asyncio
    async def test_recovery_fails_when_parked_in_python_repl(self, monkeypatch: pytest.MonkeyPatch):
        """I-3 on the real subprocess path (LocalSession._recover_session override).

        python3 -i catches SIGINT and stays at its prompt rather than exiting,
        so the exit-code recover probe fed into it can only come back as a
        syntax-error echo of the literal ``$?`` — never the digit form bash
        would produce. Recovery must therefore report failure and mark the
        session dead, not falsely "recovered".
        """
        import otto.host.session as session_mod

        # Real wall-clock waits — keep them short so the test stays fast.
        monkeypatch.setattr(session_mod, "_RECOVERY_TIMEOUT", 1.0)
        monkeypatch.setattr(session_mod, "_RECOVERY_PROBE_TIMEOUT", 0.3)
        host = LocalHost()
        try:
            result = (await host.run("python3 -i", timeout=0.3)).only
            assert result.status == Status.Error

            session = host._session_mgr._session
            assert session is not None
            assert not session.alive  # no false "recovered" while parked in the REPL
        finally:
            session = host._session_mgr._session
            if session is not None and session._pid is not None:
                # The parked python3 REPL survived our SIGINT recovery probe;
                # hard-kill it (and the now-dead bash) so no orphan lingers.
                LocalSession._signal_children(session._pid, signal.SIGKILL)
            await host.close()

    @pytest.mark.asyncio
    async def test_send_and_expect(self, local_session: LocalSession):
        await local_session.send("echo otto_marker\n")
        output = await local_session.expect(r"otto_marker", timeout=5.0)
        assert "otto_marker" in output

    @pytest.mark.asyncio
    async def test_close_terminates_process(self, local_session: LocalSession):
        await local_session.run_cmd(cmd="echo init")
        assert local_session.alive
        await local_session.close()
        assert not local_session.alive

    @pytest.mark.asyncio
    async def test_streaming_callback_receives_lines(self, local_session: LocalSession):
        """_on_output callback is invoked with each line as it arrives."""
        logged: list[str] = []
        local_session._on_output = logged.append
        result = await local_session.run_cmd(cmd="echo line1; echo line2; echo line3")
        assert result.status == Status.Success
        assert logged == ["line1", "line2", "line3"]

    def test_signal_children_tolerates_child_exiting_mid_scan(self):
        """A child that exits between the /proc scan and os.kill must not crash recovery.

        Reproduces the TOCTOU race behind the flaky
        ``test_slow_command_times_out_and_session_recovers``: _signal_children reads
        ``/proc/<pid>/stat`` to find children, then signals each with os.kill. If a
        child exits in that window, os.kill raises ProcessLookupError (ESRCH, errno 3).
        That is a sibling of FileNotFoundError (ENOENT, errno 2), not a subclass, so the
        existing handler did not catch it and recovery blew up. A vanishing child is
        exactly what we are trying to signal, so it must be swallowed silently.
        """
        # Guarantee at least one matching child so the scan reaches the os.kill call;
        # without it the loop would no-op and the test would pass vacuously.
        child = subprocess.Popen(["sleep", "30"])
        try:
            with patch("os.kill", side_effect=ProcessLookupError(3, "No such process")):
                # Must not raise — the race is benign and gets swallowed.
                LocalSession._signal_children(os.getpid(), signal.SIGINT)
        finally:
            child.terminate()
            child.wait()


# ---------------------------------------------------------------------------
# Command logging — incremental output streaming via _on_output
# ---------------------------------------------------------------------------


class TestCommandLogging:
    @pytest.mark.asyncio
    async def test_callback_called_per_line(self, session: MockSession):
        """_on_output is invoked once per output line."""
        logged: list[str] = []
        session._on_output = logged.append

        feed_task = asyncio.create_task(
            session.feed_after_write(
                f"{session._begin_marker}\nalpha\nbravo\ncharlie\n{session._end_marker_prefix}0__\n"
            )
        )
        result = await session.run_cmd(cmd="seq 3")
        await feed_task

        assert result.status == Status.Success
        assert logged == ["alpha", "bravo", "charlie"]

    @pytest.mark.asyncio
    async def test_sentinels_filtered(self, session: MockSession):
        """BEGIN/END sentinel markers never appear in _on_output calls."""
        logged: list[str] = []
        session._on_output = logged.append

        feed_task = asyncio.create_task(
            session.feed_after_write(
                f"{session._begin_marker}\ncontent\n{session._end_marker_prefix}0__\n"
            )
        )
        await session.run_cmd(cmd="echo content")
        await feed_task

        assert logged == ["content"]
        for line in logged:
            assert "__OTTO_" not in line

    @pytest.mark.asyncio
    async def test_empty_output_no_callback(self, session: MockSession):
        """Commands with no output produce zero _on_output calls."""
        logged: list[str] = []
        session._on_output = logged.append

        feed_task = asyncio.create_task(
            session.feed_after_write(f"{session._begin_marker}\n{session._end_marker_prefix}0__\n")
        )
        result = await session.run_cmd(cmd="cd /tmp")
        await feed_task

        assert result.status == Status.Success
        assert logged == []

    @pytest.mark.asyncio
    async def test_with_expects(self, session: MockSession):
        """_on_output works alongside expect auto-responses."""
        logged: list[str] = []
        session._on_output = logged.append

        feed_task = asyncio.create_task(
            session.feed_after_write(
                f"{session._begin_marker}\nPassword:",
                f"\ninstalled ok\n{session._end_marker_prefix}0__\n",
            )
        )
        result = await session.run_cmd(
            cmd="sudo apt install nginx",
            expects=[(r"Password:", "secret\n")],
        )
        await feed_task

        assert result.status == Status.Success
        # The prompt an expect answered is output: it is logged inside its line.
        assert logged == ["Password:", "installed ok"]

    @pytest.mark.asyncio
    async def test_partial_output_before_timeout(
        self, session: MockSession, monkeypatch: pytest.MonkeyPatch
    ):
        """Lines received before a timeout are still delivered to _on_output."""
        logged: list[str] = []
        received = asyncio.Event()

        def sink(line: str) -> None:
            logged.append(line)
            if line == "early line":
                received.set()

        session._on_output = sink

        # Never send the end sentinel — the command will time out, but only
        # once the line has been read: the deadline is expired on cue, so a
        # loop that runs the feeder late cannot time the command out first.
        feed_task = asyncio.create_task(
            session.feed_after_write(f"{session._begin_marker}\nearly line\n")
        )
        # Small recovery timeout so the post-timeout ``_recover_session``
        # call doesn't block this test for the full 5-second recovery
        # window (no recovery sentinel ever arrives).
        import otto.host.session as session_mod

        monkeypatch.setattr(session_mod, "_RECOVERY_TIMEOUT", 0.05)
        result = await run_cmd_expired_after(
            session, feed_task, received.wait(), cmd="long_running_cmd"
        )

        assert result.timed_out
        assert result.status == Status.Error
        # Delivered once: the timeout neither drops nor repeats a line it already logged.
        assert logged.count("early line") == 1

    @pytest.mark.asyncio
    async def test_final_output_unchanged(self, session: MockSession):
        """CommandResult.output still contains the complete output."""
        logged: list[str] = []
        session._on_output = logged.append

        feed_task = asyncio.create_task(
            session.feed_after_write(
                f"{session._begin_marker}\none\ntwo\n{session._end_marker_prefix}0__\n"
            )
        )
        result = await session.run_cmd(cmd="test")
        await feed_task

        assert result.output == "one\ntwo"
        assert logged == ["one", "two"]

    @pytest.mark.asyncio
    async def test_default_noop_callback(self, session: MockSession):
        """run_cmd works correctly with the default no-op _on_output."""
        feed_task = asyncio.create_task(
            session.feed_after_write(
                f"{session._begin_marker}\nhello\n{session._end_marker_prefix}0__\n"
            )
        )
        result = await session.run_cmd(cmd="echo hello")
        await feed_task

        assert result.status == Status.Success
        assert result.output == "hello"

    @pytest.mark.asyncio
    async def test_echoed_command_filtered(self, session: MockSession):
        """Shell echo of the wrapped command is not passed to _on_output."""
        logged: list[str] = []
        session._on_output = logged.append

        # The shell echoes the wrapped command before the BEGIN marker.
        feed_task = asyncio.create_task(
            session.feed_after_write(
                f'echo "{session._begin_marker}"; ls; echo "{session._end_marker_prefix}$?__"\n'
                f"{session._begin_marker}\n"
                f"file.txt\n"
                f"{session._end_marker_prefix}0__\n"
            )
        )
        result = await session.run_cmd(cmd="ls")
        await feed_task

        assert result.output == "file.txt"
        assert logged == ["file.txt"]


# ---------------------------------------------------------------------------
# Marker handshake timeout (_ensure_initialized)
# ---------------------------------------------------------------------------


class TestEnsureInitializedTimeout:
    """The post-open marker handshake must be bounded.

    A failed telnet login leaves the device in its login-prompt loop — no
    shell spawns, so the READY marker never appears. Without a bound the
    handshake hangs forever; with one it must surface a clear error.
    """

    @pytest.mark.asyncio
    async def test_missing_marker_raises_clear_error(self):
        """Marker never arrives -> ConnectionError, not an indefinite hang."""
        s = MockSession()
        s._init_timeout = 0.05  # shrink so the test is fast
        await s.open_transport()
        # Never feed the READY marker — simulates a stuck login prompt.

        with pytest.raises(ConnectionError, match="never became ready"):
            await s._ensure_initialized()

        assert s.alive is False
        assert s._initialized is False

    @pytest.mark.asyncio
    async def test_eof_during_handshake_raises_clear_error(self):
        """Peer EOF mid-handshake also surfaces as a clear error."""
        s = MockSession()
        s._init_timeout = 5.0  # EOF fires first; timeout shouldn't be reached
        await s.open_transport()

        # EOF is the event, so it rides ``then``, ordered after the handshake
        # probe write.
        drop_task = asyncio.create_task(s.feed_after_write(then=s.feed_eof))
        with pytest.raises(ConnectionError, match="never became ready"):
            await s._ensure_initialized()
        await drop_task

        assert s.alive is False


class TestHandshakeFailureNamesTheRealCondition:
    """The readiness failure must not accuse the device of being down (#260).

    ``_fail_init`` is reachable ONLY from ``_handshake``, which runs only after
    ``open_transport()`` has already returned — for telnet the transport is established
    before the session is even built. So by construction the transport is up
    every time this message is raised, and "the device is unresponsive" is
    never true here. On a Zephyr console it sent a real investigation after
    power and credentials while the guest was up, answering TCP, and simply
    holding its one client slot.
    """

    async def _fail_the_handshake(self, frame: CommandFrame | None = None) -> str:
        """Run a handshake that never confirms; return the raised message."""
        s = MockSession(command_frame=frame)
        s._init_timeout = 0.05
        await s.open_transport()
        with pytest.raises(ConnectionError) as exc_info:
            await s._ensure_initialized()
        return str(exc_info.value)

    @pytest.mark.asyncio
    async def test_never_claims_the_device_is_unresponsive(self):
        """The transport answered — only the readiness handshake failed."""
        message = await self._fail_the_handshake()
        assert "unresponsive" not in message

    @pytest.mark.asyncio
    async def test_says_the_transport_was_open(self):
        """Name what IS known, so the reader starts at the shell, not the wire."""
        message = await self._fail_the_handshake()
        assert "never became ready" in message, "the stable stem callers match on"
        assert "connect" in message.lower()

    @pytest.mark.asyncio
    async def test_single_client_console_names_the_held_slot(self):
        """A Zephyr console: the one condition that actually produces this."""
        message = await self._fail_the_handshake(ZephyrFrame())
        assert "single client" in message.lower() or "one client" in message.lower()

    @pytest.mark.asyncio
    async def test_single_client_console_never_blames_credentials(self):
        """A Zephyr console has no login, so creds can never be the cause."""
        message = await self._fail_the_handshake(ZephyrFrame())
        assert "credential" not in message.lower()
        assert "login" not in message.lower()

    @pytest.mark.asyncio
    async def test_login_capable_dialect_keeps_the_credentials_hint(self):
        """Don't lose a TRUE diagnostic: a bash shell does have a login."""
        message = await self._fail_the_handshake()
        assert "credential" in message.lower()


class TestSingleClientConsoleIsDeclared:
    """Which dialects own a console that serves exactly one client (#260)."""

    def test_bash_is_not_single_client(self):
        assert BashFrame.single_client_console is False

    def test_zephyr_is_single_client(self):
        assert ZephyrFrame.single_client_console is True

    def test_zephyr_serial_inherits_single_client(self):
        """A serial line is if anything MORE exclusive than the telnet slot."""
        assert ZephyrSerialFrame.single_client_console is True


@pytest.mark.asyncio
@pytest.mark.parametrize("fail_plain", [False, True])
async def test_close_all_stops_at_the_first_failed_default(fail_plain):
    """Gathering the defaults would start later closes even when the first raises.

    Only SSH can have a plain default, and its channel close is synchronous.
    A console drains its one line and cannot have a second session.
    """
    mgr = session_manager(name="h")
    mgr._session = default = AsyncMock(spec=ShellSession)
    mgr._plain_session = plain = AsyncMock(spec=ShellSession)
    mgr._baseline_user = "alice"
    mgr._named_sessions["work"] = named = AsyncMock(spec=HostSession)
    error = RuntimeError("channel close failed")
    failing = plain if fail_plain else default
    failing.close.side_effect = error

    with pytest.raises(RuntimeError, match="channel close failed") as caught:
        await mgr.close_all()

    assert caught.value is error
    default.close.assert_awaited_once_with()
    assert plain.close.await_count == int(fail_plain)
    named.close.assert_not_called()
    assert mgr._session is (None if fail_plain else default)
    assert mgr._baseline_user == (None if fail_plain else "alice")
    assert mgr._plain_session is plain
    assert mgr._named_sessions == {"work": named}


@pytest.mark.asyncio
async def test_close_all_cancelled_during_release_abandons_the_sessions_not_closed():
    from otto.cancel_safe import result_within
    from tests._fixtures.clock import LONG_DEADLINE

    async def release():
        # Deliver cancellation at the first suspension inside the default close.
        closing = asyncio.current_task()
        assert closing is not None
        closing.cancel()
        await asyncio.Event().wait()

    mgr = session_manager(name="h")
    mgr._session = default = AsyncMock(spec=ShellSession)
    default.close.side_effect = release
    mgr._named_sessions["work"] = named = AsyncMock(spec=HostSession)
    named._session = MagicMock(spec=ShellSession)
    mgr._named_session_locks["work"] = asyncio.Lock()
    with pytest.raises(asyncio.CancelledError):
        await result_within(mgr.close_all(), LONG_DEADLINE)

    default.close.assert_awaited_once_with()
    default._abandon.assert_called_once_with()
    named.close.assert_not_called()
    named._session._abandon.assert_called_once_with()
    assert (mgr._session, mgr._named_sessions) == (None, {})
    assert mgr._named_session_locks == {}


@pytest.mark.asyncio
async def test_an_abandoned_telnet_session_aborts_its_client_at_once():
    """A named session's client is its own: nothing else would let go of the line."""
    reader, writer, _ = fake_stream([])
    client = stream_client(reader, writer, single_client=True)
    session = TelnetSession(reader, writer, client=client)
    with patch.object(client, "abort", wraps=client.abort) as abort:
        session._abandon()
    abort.assert_called_once_with()
    assert (client.reader, client.writer) == (None, None)


@pytest.mark.asyncio
async def test_an_abandoned_ssh_session_ends_a_channel_that_still_has_text_to_send():
    """Its connection may stay open, so the channel cannot wait for a shell that never reads."""
    done = asyncio.Event()

    async def never_reads(process) -> None:
        await done.wait()

    async with (
        ssh_server(
            Offered(), accepted_password=DEVICE_PASSWORD, process_factory=never_reads
        ) as port,
        asyncssh.connect(
            "127.0.0.1", port, username="u", password=DEVICE_PASSWORD, known_hosts=None, config=None
        ) as conn,
    ):
        session = SshSession(conn, terminal=False)  # no line editor reads it on the server
        try:
            await session.open_transport()
            channel = session._process.channel
            await session.write_transport(data="x" * (8 << 20))
            assert channel.get_write_buffer_size() > 0, "the send window is full"
            session._abandon()
            await asyncio.wait_for(channel.wait_closed(), 5.0)
        finally:
            done.set()


def test_an_abandoned_ssh_session_is_closed_though_its_abort_fails():
    session = SshSession(MagicMock())
    session._process = process = MagicMock()
    process.channel.abort.side_effect = OSError("gone")
    with pytest.raises(OSError, match="gone"):
        session._abandon()
    assert session._closed
    session._abandon()
    process.channel.abort.assert_called_once_with()


@pytest.mark.asyncio
@pytest.mark.parametrize("fails", [False, True])
async def test_close_all_closes_a_session_registered_while_another_one_closes(fails):
    """Nothing leaves the registry unclosed, and a close that raises is not tried again."""
    mgr = session_manager(name="h")
    late = AsyncMock(spec=HostSession)

    async def release() -> None:
        await asyncio.sleep(0)
        mgr._named_sessions["late"] = late
        if fails:
            raise OSError("gone")

    mgr._named_sessions["work"] = work = AsyncMock(spec=HostSession)
    work.close.side_effect = release
    await asyncio.wait_for(mgr.close_all(), LONG_DEADLINE)
    work.close.assert_awaited_once_with()
    late.close.assert_awaited_once_with()
    assert mgr._named_sessions == {}


@pytest.mark.asyncio
async def test_close_all_releases_a_lone_default_once():
    mgr = session_manager(name="h")
    mgr._session = default = AsyncMock(spec=ShellSession)
    mgr._baseline_user = "alice"
    await mgr.close_all()
    await mgr.close_all()
    default.close.assert_awaited_once_with()
    assert mgr._session is None
    assert mgr._baseline_user is None


def test_session_manager_current_user_falls_back_to_login():

    conn = MagicMock(spec=["credentials"])
    conn.credentials = ("alice", "pw")
    mgr = session_manager(connections=conn, name="h")
    assert mgr.current_user == "alice"  # no default session built yet


def test_session_manager_current_user_empty_without_connections():

    mgr = session_manager(name="local")  # connections=None (e.g. LocalHost)
    assert mgr.current_user == ""


def test_session_manager_current_user_tolerates_connections_without_credentials():
    """Seeding runs _login_user on every session build, so a connection
    manager that exposes no ``credentials`` (minimal test fakes, loginless
    transports) must fall back to '' rather than raise."""
    import types

    mgr = session_manager(connections=types.SimpleNamespace(), name="h")
    assert mgr._login_user() == ""
    assert mgr.current_user == ""
    s = MockSession()
    mgr._seed_user(s)  # must not raise
    assert s.current_user == ""


def test_session_manager_seed_user_stamps_login_user():

    conn = MagicMock(spec=["credentials"])
    conn.credentials = ("alice", "pw")
    mgr = session_manager(connections=conn, name="h")
    s = MockSession()
    mgr._seed_user(s)
    assert s.current_user == "alice"


def test_session_manager_set_current_user_updates_default_session():

    conn = MagicMock(spec=["credentials"])
    conn.credentials = ("alice", "pw")
    mgr = session_manager(connections=conn, name="h")
    s = MockSession()
    s._alive = True
    mgr._session = s
    mgr._set_current_user("root")
    assert s.current_user == "root"
    assert mgr.current_user == "root"


def test_session_manager_accepts_creds_arg():
    from otto.host.login_proxy import Cred

    mgr = session_manager(name="h", creds=[Cred(login="root", password="pw")], host_id="h")
    assert mgr._creds == [Cred(login="root", password="pw")]
    assert mgr._host_id == "h"


@pytest.mark.asyncio
async def test_host_session_current_user_delegates_to_shell():

    shell = MockSession()
    shell.current_user = "alice"
    hs = host_session("n", shell, lambda *_: None, lambda *_: None, lambda _: None)
    assert hs.current_user == "alice"


@pytest.mark.asyncio
async def test_host_session_switch_user_without_resolver_raises():

    shell = MockSession()
    hs = host_session("n", shell, lambda *_: None, lambda *_: None, lambda _: None)
    with pytest.raises(NotImplementedError):
        await hs.switch_user(user="root")


def _realistic_shell_expect(shell, **model_kw) -> None:
    """Back ``shell.send``/``shell.expect`` with one honest :class:`ShellModel`.

    The fake this replaced answered ``"Password:"`` to every read that was not
    a probe reply -- a shell that re-challenges after being answered, which is
    a REJECTED password, not a prompt. It also had no idea WHO it was, so it
    could not tell a switch that took from one that did not. The model does
    both, and takes its starting identity from ``shell.current_user`` so the
    fake cannot disagree with the session it stands for.
    """
    model = ShellModel(user=shell.current_user, challenges=True, **model_kw)

    async def _send(text, **_k) -> None:
        model.wrote(text)

    async def _expect(*_a, **_k) -> str:
        return model.reply() or ""

    shell.send = AsyncMock(side_effect=_send)
    shell.expect = AsyncMock(side_effect=_expect)
    shell.model = model


@pytest.mark.asyncio
async def test_host_session_switch_user_elevates_and_stamps():
    from otto.host.login_proxy import Cred

    shell = AsyncMock(spec=ShellSession)
    shell.current_user = "alice"
    _realistic_shell_expect(shell)
    hs = host_session(
        "n",
        shell,
        lambda *_: None,
        lambda *_: None,
        lambda _: None,
        creds=[Cred(login="root", password="rootpw")],
        host_id="n",
    )
    await hs.switch_user(user="root")
    assert shell.current_user == "root"
    sent = [c.args[0] for c in shell.send.await_args_list]
    assert "su - root\n" in sent
    # The password reaches the session still wrapped.
    assert SecretStr("rootpw") in sent


@pytest.mark.asyncio
async def test_host_session_as_user_restores_previous():
    from otto.host.login_proxy import Cred

    shell = AsyncMock(spec=ShellSession)
    shell.current_user = "alice"
    _realistic_shell_expect(shell)
    hs = host_session(
        "n",
        shell,
        lambda *_: None,
        lambda *_: None,
        lambda _: None,
        creds=[Cred(login="root", password="rootpw")],
        host_id="n",
    )
    async with hs.as_user(user="root"):
        assert shell.current_user == "root"
    assert shell.current_user == "alice"


@pytest.mark.asyncio
async def test_host_session_as_user_undo_survives_cancellation():
    """The named-session twin of PosixPrivilege.as_user's shielded undo: a
    cancellation landing while the undo chain runs must still restore the
    prior user before re-raising."""
    from otto.host.login_proxy import Cred

    shell = AsyncMock(spec=ShellSession)
    shell.current_user = "alice"
    _realistic_shell_expect(shell)

    model_send = shell.send.side_effect

    async def _yielding_send(*a, **k) -> None:
        # Suspend on every send so a cancel CAN land mid-undo -- but still feed
        # the model. Replacing the side effect outright freezes the shell as
        # the login user, and the resync's identity check then fails a switch
        # this test is not about.
        await asyncio.sleep(0)
        await model_send(*a, **k)

    shell.send.side_effect = _yielding_send
    hs = host_session(
        "n",
        shell,
        lambda *_: None,
        lambda *_: None,
        lambda _: None,
        creds=[Cred(login="root", password="rootpw")],
        host_id="n",
    )

    inside = asyncio.Event()
    release = asyncio.Event()

    async def body() -> None:
        async with hs.as_user(user="root"):
            inside.set()
            await release.wait()

    task = asyncio.ensure_future(body())
    await inside.wait()
    task.cancel()  # lands at release.wait(); the finally-undo starts
    await asyncio.sleep(0)
    task.cancel()  # second cancel, mid-undo: must be held by compensate
    with pytest.raises(asyncio.CancelledError):
        await task
    sent = [c.args[0] for c in shell.send.await_args_list]
    assert "exit\n" in sent, "the undo hop never ran — cancel tore the unwind"
    assert shell.current_user == "alice"


@pytest.mark.asyncio
async def test_a_dead_session_has_nothing_to_undo():
    """A session that died inside the block is typed no undo, and the block's error escapes.

    Before: the undo's ``exit`` went to the dead transport, and the
    login-proxy error it raised replaced the block's own.
    """
    from otto.host.login_proxy import Cred

    shell = AsyncMock(spec=ShellSession)
    shell.current_user = "alice"
    _realistic_shell_expect(shell)
    hs = host_session(
        "n",
        shell,
        lambda *_: None,
        lambda *_: None,
        lambda _: None,
        creds=[Cred(login="root", password="rootpw")],
        host_id="n",
    )
    sent: list[int] = []

    async def body() -> None:
        async with hs.as_user(user="root"):
            sent.append(len(shell.send.await_args_list))
            shell.alive = False
            shell.send.side_effect = ConnectionResetError("the transport is gone")
            raise RuntimeError("transport lost")

    with pytest.raises(RuntimeError, match="transport lost"):
        await body()
    assert [len(shell.send.await_args_list)] == sent


@pytest.mark.asyncio
async def test_default_session_seeds_current_user_from_login():
    """The default session is stamped with the login user at build time."""
    import types

    conn = types.SimpleNamespace(credentials=("alice", SecretStr("pw")))
    built: list[MockSession] = []
    feeders: list[asyncio.Task[None]] = []

    def factory() -> MockSession:
        s = MockSession()
        built.append(s)
        # The session only exists once the manager builds it, so its feeder is
        # armed here — synchronously, before the handshake write it waits on.
        feeders.append(
            asyncio.create_task(s.feed_after_write(identity_handshake_reply(s._ready_marker)))
        )
        return s

    mgr = session_manager(connections=conn, name="h", session_factory=factory)
    task = asyncio.create_task(mgr.send("hello\n"))  # triggers default-session build
    await task
    await asyncio.gather(*feeders)
    assert mgr._session is built[0]
    assert mgr._session.current_user == "alice"
    assert mgr.current_user == "alice"


@pytest.mark.asyncio
async def test_open_session_seeds_named_session_current_user_from_login():
    """A freshly opened named session is stamped with the login user."""
    import types

    conn = types.SimpleNamespace(credentials=("alice", SecretStr("pw")))
    built: list[MockSession] = []
    feeders: list[asyncio.Task[None]] = []

    def factory() -> MockSession:
        s = MockSession()
        built.append(s)
        # Armed at build time — see the default-session twin above.
        feeders.append(
            asyncio.create_task(s.feed_after_write(identity_handshake_reply(s._ready_marker)))
        )
        return s

    mgr = session_manager(connections=conn, name="h", session_factory=factory)
    task = asyncio.create_task(mgr.open_session(name="mon"))
    hs = await task
    await asyncio.gather(*feeders)
    assert hs.current_user == "alice"


@pytest.mark.asyncio
async def test_named_session_elevation_does_not_touch_default():
    """Elevating a named session leaves another (default) session untouched."""
    from otto.host.login_proxy import Cred

    default_shell = MockSession()
    default_shell.current_user = "alice"
    named_shell = AsyncMock(spec=ShellSession)
    named_shell.current_user = "alice"
    _realistic_shell_expect(named_shell)
    hs = host_session(
        "mon",
        named_shell,
        lambda *_: None,
        lambda *_: None,
        lambda _: None,
        creds=[Cred(login="root", password="rootpw")],
        host_id="mon",
    )
    await hs.switch_user(user="root")
    assert named_shell.current_user == "root"  # named session elevated
    assert default_shell.current_user == "alice"  # the other session untouched


@pytest.mark.asyncio
async def test_host_session_as_user_nested_restores_each_level():
    """Nested as_user blocks restore the prior user at each level."""
    from otto.host.login_proxy import Cred

    shell = AsyncMock(spec=ShellSession)
    shell.current_user = "alice"
    _realistic_shell_expect(shell)
    hs = host_session(
        "mon",
        shell,
        lambda *_: None,
        lambda *_: None,
        lambda _: None,
        creds=[Cred(login="bob", password="pw"), Cred(login="root", password="pw")],
        host_id="mon",
    )
    async with hs.as_user(user="bob"):
        assert shell.current_user == "bob"
        async with hs.as_user(user="root"):
            assert shell.current_user == "root"
        assert shell.current_user == "bob"  # inner block restored to bob
    assert shell.current_user == "alice"  # outer block restored to alice


@pytest.mark.asyncio
async def test_host_session_as_user_undo_via_ordering_observable():
    """HostSession path (its own separate undo loop): a proxy with a CUSTOM

    undo makes the ``via`` handed to each reverse hop observable. Undo #1
    (mysql) must see via=admin and undo #2 (admin) must see via=root, each
    carrying the FULL via cred (password intact). Guards the ``applied[-i-2]``
    reverse index + full-cred lookup in ``HostSession.as_user``, which the only
    built-in proxy (``su``, no custom undo) can never exercise.
    """
    from otto.host.login_proxy import Cred, register_login_proxy

    captured: list[tuple[str, str, str | None]] = []

    async def fake_fn(io, ctx):
        await io.send(f"become {ctx.target.login}\n")

    async def fake_undo(io, ctx):
        captured.append(
            (
                ctx.target.login,
                ctx.via.login,
                None if ctx.via.password is None else ctx.via.password.get_secret_value(),
            )
        )
        await io.send("leave\n")

    register_login_proxy("task6-fake-undo-session", fake_fn, undo=fake_undo, overwrite=True)

    shell = AsyncMock(spec=ShellSession)
    shell.current_user = "root"
    # This proxy switches with `become`/`leave`, not `su` -- tell the model, or
    # the shell it stands for reports one identity forever and the resync's
    # identity check reads a working hop as one that never took.
    _realistic_shell_expect(
        shell,
        switch_re=re.compile(r"^\s*become\b(.*)$", re.MULTILINE),
        exit_re=re.compile(r"^\s*leave\s*$", re.MULTILINE),
    )
    hs = host_session(
        "mon",
        shell,
        lambda *_: None,
        lambda *_: None,
        lambda _: None,
        creds=[
            Cred(login="root", password="rootpw"),
            Cred(login="admin", password="adminpw", proxy="task6-fake-undo-session", via="root"),
            Cred(login="mysql", password="mysqlpw", proxy="task6-fake-undo-session", via="admin"),
        ],
        host_id="mon",
    )

    async with hs.as_user(user="mysql"):
        assert captured == []  # nothing undone until the block exits

    assert captured == [
        ("mysql", "admin", "adminpw"),  # undo #1: reverse-innermost, via = admin cred
        ("admin", "root", "rootpw"),  # undo #2: via = root cred (the prior user)
    ]


# ---------------------------------------------------------------------------
# Login-proxy hop replay at session establishment (Task 7)
# ---------------------------------------------------------------------------

from types import SimpleNamespace

from otto.host.login_proxy import Cred, LoginProxyError, register_login_proxy
from otto.logger.mode import LogMode


class _ImmediateSession(ShellSession):
    """A ``ShellSession`` whose handshake succeeds instantly, backed by a model.

    Mirrors ``_AliveStubSession`` in test_session_logging.py — no async
    orchestration is needed to drive it past readiness, so these tests can
    call ``_ensure_session``/``open_session`` directly and assert on the
    raw writes a login-proxy hop produces.

    Reads are answered by a :class:`ShellModel` rather than a canned string,
    because the resync no longer just checks that SOMETHING answered: it reads
    the identity out of the reply. A fake that replays one fixed string cannot
    say who it is, so it cannot distinguish a switch that took from one that
    did not — the exact blindness the identity check exists to remove.

    Args:
        user: the login this shell starts as (the connection's own credential).
        prompts: whether a switch challenges for a password. Most hops here
            send the password unconditionally without waiting for a prompt;
            set it for the test that drives the built-in proxy's prompt path.
        switch_re: this host's user-switching verb, when it is not ``su``.
    """

    def __init__(self, *, user: str = "admin", prompts: bool = False, **model_kw: object) -> None:
        super().__init__()
        self.writes: list[str] = []
        self.closed = False
        self.model = ShellModel(user=user, challenges=prompts, **model_kw)  # ty: ignore[invalid-argument-type]

    async def open_transport(self) -> None: ...

    async def write_transport(self, data: str | SecretStr) -> None:
        data = reveal(data)  # what the transport writes
        self.writes.append(data)
        self.model.wrote(data)

    async def _take_unread(self) -> str:
        return ""

    async def read_transport_until(self, pattern: re.Pattern[str]) -> str:
        reply = self.model.reply()
        if reply is None:
            # Nothing to say. That is not a broken fake — the login-proxy
            # engine WATCHES for a credential prompt during its settle, so
            # every hop performs one read that a non-prompting shell has no
            # answer for, and timing out is exactly what a real expect() does.
            raise asyncio.TimeoutError("this fake's shell has nothing further to say")
        return reply

    async def close(self) -> None:
        self.closed = True
        self._alive = False
        self._initialized = False

    async def _ensure_initialized(self) -> None:
        self._initialized = True
        self._alive = True


def _proxy_connections(
    hops: list[Cred],
    login_target: str = "mysql",
    credentials: tuple[str, str | None] = ("admin", "adminpw"),
) -> SimpleNamespace:
    """Minimal connections fake exposing exactly what ``_apply_login_proxy`` reads."""
    return SimpleNamespace(credentials=credentials, login_target=login_target, proxy_hops=hops)


async def _task7_hop_with_password(io, ctx) -> None:
    """Fake registered proxy: send + a redacted password line — no expect() needed."""
    await io.send(f"su {ctx.target.login}\n")
    if ctx.target.password is not None:
        await io.send(ctx.target.password.get_secret_value() + "\n", log=LogMode.NEVER)


def _without_resync_writes(writes: list[str]) -> list[str]:
    """Drop the engine's post-transition echo-proof `$?`-digit resync probes.

    ``run_proxy``/``run_undo`` now end every hop with a resync (see
    ``otto.host.login_proxy._resync_shell``) — filter its noise out before
    asserting on the exact write sequence a test cares about.
    """
    return [w for w in writes if not (probe_marker(w) or "").endswith(RECOVER_SUFFIX)]


class TestLoginProxyAtSessionEstablishment:
    """Task 7: ``_apply_login_proxy`` replay in both session-establishment paths."""

    @pytest.mark.asyncio
    async def test_ensure_session_applies_proxy_hop_default_session(self):
        """Default session: a passwordless hop via the built-in su proxy replays + stamps user."""
        hop = Cred(login="mysql", proxy="su", via="admin")
        conn = _proxy_connections([hop])
        built: list[_ImmediateSession] = []

        def factory() -> _ImmediateSession:
            s = _ImmediateSession()
            built.append(s)
            return s

        mgr = session_manager(
            connections=conn,
            name="h",
            session_factory=factory,
            host_id="h",
        )
        await mgr._ensure_session()

        assert mgr._session is built[0]
        assert mgr._session.current_user == "mysql"
        assert "su - mysql\n" in built[0].writes
        assert len(built) == 1  # a proxy success must not trigger a rebuild

    @pytest.mark.asyncio
    async def test_ensure_session_no_hops_stamps_login_target_only(self):
        """No proxy_hops -> plain direct login: existing behavior intact, no proxy sends."""
        conn = _proxy_connections([], login_target="alice", credentials=("alice", SecretStr("pw")))
        built: list[_ImmediateSession] = []

        def factory() -> _ImmediateSession:
            s = _ImmediateSession()
            built.append(s)
            return s

        mgr = session_manager(
            connections=conn,
            name="h",
            session_factory=factory,
            host_id="h",
        )
        await mgr._ensure_session()

        assert mgr._session.current_user == "alice"
        assert built[0].writes == []

    @pytest.mark.asyncio
    async def test_ensure_session_password_hop_redacted_in_log(self):
        """A hop's password send arrives with log=NEVER — never reaches the command-log sink."""
        register_login_proxy("task7-hop-pw", _task7_hop_with_password, overwrite=True)
        hop = Cred(login="mysql", password="mysqlpw", proxy="task7-hop-pw", via="admin")
        conn = _proxy_connections([hop])
        logged_cmds: list[tuple[str, LogMode]] = []

        mgr = session_manager(
            connections=conn,
            name="h",
            session_factory=_ImmediateSession,
            log_command=lambda cmd, mode: logged_cmds.append((cmd, mode)),
            host_id="h",
        )
        await mgr._ensure_session()

        assert mgr._session.current_user == "mysql"
        assert _without_resync_writes(mgr._session.writes) == ["su mysql\n", "mysqlpw\n"]
        assert ("su mysql", LogMode.NORMAL) in logged_cmds
        assert not any(cmd == "mysqlpw" for cmd, _ in logged_cmds)

    @pytest.mark.asyncio
    async def test_ensure_session_builtin_su_hop_drives_expect(self):
        """The built-in su proxy's expect()-driven password prompt, end to end.

        Covers ``_SessionProxyIO.expect()`` (the redirect-based hop-with-password
        test above uses a fake proxy that never calls ``expect()``): asserts the
        matched prompt is logged via ``_log_output`` and the password itself
        still never reaches ``_log_command``.
        """
        hop = Cred(login="mysql", password="mysqlpw", proxy="su", via="admin")
        conn = _proxy_connections([hop])
        logged_cmds: list[tuple[str, LogMode]] = []
        logged_out: list[tuple[str, LogMode]] = []

        def factory() -> _ImmediateSession:
            return _ImmediateSession(prompts=True)

        mgr = session_manager(
            connections=conn,
            name="h",
            session_factory=factory,
            log_command=lambda cmd, mode: logged_cmds.append((cmd, mode)),
            log_output=lambda out, mode: logged_out.append((out, mode)),
            host_id="h",
        )
        await mgr._ensure_session()

        assert mgr._session.current_user == "mysql"
        assert _without_resync_writes(mgr._session.writes) == ["su - mysql\n", "mysqlpw\n"]
        assert ("su - mysql", LogMode.NORMAL) in logged_cmds
        assert not any(cmd == "mysqlpw" for cmd, _ in logged_cmds)
        # The model's prompt text, verbatim: what matters is that the string
        # expect() matched reached _log_output, not its exact spelling.
        assert ("Password:", LogMode.NORMAL) in logged_out

    @pytest.mark.asyncio
    async def test_ensure_session_multi_hop_via_chain_ordering(self):
        """Each hop after the first receives the PREVIOUS hop's login as `via`.

        Also pins that `via` is the FULL cred (password intact), resolved from
        ``self._creds`` via ``cred_for`` — a regression back to a bare
        ``Cred(login=via_login)`` would capture ``None`` for the via password
        and fail. Mirrors Task 6's undo-ordering observability test.
        """
        captured: list[tuple[str, str, str | None]] = []

        async def _record_via(io, ctx) -> None:
            captured.append(
                (
                    ctx.target.login,
                    ctx.via.login,
                    None if ctx.via.password is None else ctx.via.password.get_secret_value(),
                )
            )
            await io.send(f"become {ctx.target.login}\n")

        register_login_proxy("task7-record-via", _record_via, overwrite=True)
        hops = [
            Cred(login="admin", password="adminpw", proxy="task7-record-via", via="root"),
            Cred(login="mysql", password="mysqlpw", proxy="task7-record-via", via="admin"),
        ]
        conn = _proxy_connections(hops, login_target="mysql", credentials=("root", "rootpw"))

        def factory() -> _ImmediateSession:
            # Logged in as root, and this host switches with `become`, not `su`.
            return _ImmediateSession(
                user="root", switch_re=re.compile(r"^\s*become\b(.*)$", re.MULTILINE)
            )

        # SessionManager._creds is the list _apply_login_proxy resolves `via`
        # against (the full cred, incl. password) — the same list HostSession
        # elevation uses. The via accounts must carry passwords here so a bare
        # Cred(login=...) regression is observable.
        mgr = session_manager(
            connections=conn,
            name="h",
            session_factory=factory,
            host_id="h",
            creds=[
                Cred(login="root", password="rootpw"),
                *hops,
            ],
        )
        await mgr._ensure_session()

        assert captured == [
            ("admin", "root", "rootpw"),  # hop #1: via = full root cred (password intact)
            ("mysql", "admin", "adminpw"),  # hop #2: via = full admin cred (password intact)
        ]
        assert mgr._session.current_user == "mysql"

    @pytest.mark.asyncio
    async def test_ensure_session_failed_hop_raises_and_tears_down(self):
        """A hop whose proxy raises tears the session down; the failure is not retried."""

        async def _boom(io, ctx) -> None:
            raise RuntimeError("boom")

        register_login_proxy("task7-boom", _boom, overwrite=True)
        hop = Cred(login="mysql", proxy="task7-boom", via="admin")
        conn = _proxy_connections([hop])
        built: list[_ImmediateSession] = []

        def factory() -> _ImmediateSession:
            s = _ImmediateSession()
            built.append(s)
            return s

        mgr = session_manager(
            connections=conn,
            name="h",
            session_factory=factory,
            host_id="h",
        )

        with pytest.raises(LoginProxyError):
            await mgr._ensure_session()

        assert mgr._session is None
        assert len(built) == 1  # the one-retry was NOT consumed by a proxy failure
        assert built[0].closed  # torn down, not left dangling

    @pytest.mark.asyncio
    async def test_open_session_applies_proxy_hop(self):
        """Named session (open_session): same hop replay + current_user stamp."""
        hop = Cred(login="mysql", proxy="su", via="admin")
        conn = _proxy_connections([hop])
        built: list[_ImmediateSession] = []

        def factory() -> _ImmediateSession:
            s = _ImmediateSession()
            built.append(s)
            return s

        mgr = session_manager(
            connections=conn,
            name="h",
            session_factory=factory,
            host_id="h",
        )
        hs = await mgr.open_session(name="mon")

        assert hs.current_user == "mysql"
        assert "su - mysql\n" in built[0].writes

    @pytest.mark.asyncio
    async def test_open_session_failed_hop_leaves_no_named_session(self):
        """A failed hop tears the named session down and leaves no dict entry."""

        async def _boom(io, ctx) -> None:
            raise RuntimeError("boom")

        register_login_proxy("task7-boom-named", _boom, overwrite=True)
        hop = Cred(login="mysql", proxy="task7-boom-named", via="admin")
        conn = _proxy_connections([hop])
        built: list[_ImmediateSession] = []

        def factory() -> _ImmediateSession:
            s = _ImmediateSession()
            built.append(s)
            return s

        mgr = session_manager(
            connections=conn,
            name="h",
            session_factory=factory,
            host_id="h",
        )

        with pytest.raises(LoginProxyError):
            await mgr.open_session(name="mon")

        assert "mon" not in mgr._named_sessions
        assert built[0].closed

    @pytest.mark.asyncio
    async def test_apply_login_proxy_tolerates_connections_without_proxy_hops(self):
        """A minimal connections fake with no proxy_hops/login_target attrs is a no-op."""
        mgr = session_manager(connections=SimpleNamespace(), name="h")
        s = _ImmediateSession()
        s.current_user = "alice"
        await mgr._apply_login_proxy(s)
        assert s.current_user == "alice"  # untouched
        assert s.writes == []


# ---------------------------------------------------------------------------
# Proxied exec routing (Task 8)
# ---------------------------------------------------------------------------

from otto.result import CommandResult


def idle_exec_sessions(mgr: SessionManager) -> list[HostSession]:
    """Every idle pooled exec session *mgr* holds, across its per-user free-lists."""
    return [session for idle in mgr._exec_pools.values() for session in idle]


class _StubExecSession(ShellSession):
    """Immediate-handshake session with a canned, call-recording ``run_cmd``.

    Mirrors ``_AliveStubSession`` in test_session_logging.py — these tests
    only care about *which path* ``exec()`` takes (raw exec factory vs.
    pooled named session), not real transport/frame parsing.
    """

    def __init__(self) -> None:
        super().__init__()
        self.run_cmd_calls: list[str] = []
        self.writes: list[str] = []
        # The proxied-exec tests log in as `admin` and hop to `mysql` with a
        # passwordless built-in `su`; the model follows that switch so the
        # resync's identity check sees the target it was promised.
        self.model = ShellModel(user="admin", challenges=False)

    async def open_transport(self) -> None: ...

    async def write_transport(self, data: str | SecretStr) -> None:
        data = reveal(data)  # what the transport writes
        self.writes.append(data)
        self.model.wrote(data)

    async def _take_unread(self) -> str:
        return ""

    async def read_transport_until(self, pattern: re.Pattern[str]) -> str:
        reply = self.model.reply()
        if reply is None:
            raise asyncio.TimeoutError("stub does not read: this shell does not prompt")
        return reply

    async def close(self) -> None:
        self._alive = False
        self._initialized = False

    async def _ensure_initialized(self) -> None:
        self._initialized = True
        self._alive = True

    async def run_cmd(
        self,
        cmd: str,
        expects=None,
        timeout: float | None = None,
        on_output=None,
        redact: bool = False,
        write_progress=None,
        exec_input=None,
    ) -> CommandResult:
        self.run_cmd_calls.append(cmd)
        return CommandResult(status=Status.Success, output="OUT", command=cmd, retcode=0)


class TestExecProxyRouting:
    """``exec()`` runs on the proxied pool whenever the login is proxied
    (non-empty ``proxy_hops``), so it runs as the target, not the via-user.

    Only the pooled named-session path
    (``_acquire_exec_session`` -> ``open_session``) replays hops, via
    ``_apply_login_proxy``.
    """

    @pytest.mark.asyncio
    async def test_hops_present_uses_the_pool(self):
        """A proxied login (non-empty proxy_hops) runs on a pooled session that replays the hops."""
        hop = Cred(login="mysql", proxy="su", via="admin")
        conn = _proxy_connections([hop], login_target="mysql", credentials=("admin", "adminpw"))
        conn.term = "ssh"
        conn.ssh = AsyncMock()
        mgr = session_manager(
            connections=conn,
            session_factory=_StubExecSession,
            host_id="h",
        )
        result = await mgr.exec_pooled(cmd="id", timeout=10.0, log=LogMode.NORMAL)

        conn.ssh.assert_not_awaited()  # no direct login as the via-user
        assert result.output == "OUT"
        # the pooled session actually ran the command and ended up stamped
        # as the proxied target, not the direct-auth via-user
        assert len(idle_exec_sessions(mgr)) == 1
        pooled = idle_exec_sessions(mgr)[0]
        assert pooled.current_user == "mysql"
        assert pooled._session.run_cmd_calls == ["id"]

    @pytest.mark.asyncio
    async def test_ssh_term_with_hops_skips_inline_create_process(self):
        """Even with ``term='ssh'`` configured, hops route through the pool —
        never the inline ``ssh_conn.create_process`` exec channel (which
        can't replay proxy hops).
        """
        conn = SimpleNamespace(
            credentials=("admin", "adminpw"),
            login_target="mysql",
            proxy_hops=[Cred(login="mysql", proxy="su", via="admin")],
            term="ssh",
            ssh=AsyncMock(),
        )
        mgr = session_manager(
            connections=conn,
            session_factory=_StubExecSession,
            host_id="h",
        )
        result = await mgr.exec_pooled(cmd="id", timeout=10.0, log=LogMode.NORMAL)

        conn.ssh.assert_not_awaited()  # no direct login as the via-user
        assert result.output == "OUT"
        assert idle_exec_sessions(mgr)[0].current_user == "mysql"


class TestHostSessionRunTimeout:
    """HostSession.run is a public entry point and validates like BaseHost.run."""

    @pytest.mark.asyncio
    async def test_default_is_the_shared_constant(self):
        from otto.host.host import DEFAULT_COMMAND_TIMEOUT
        from otto.host.session import HostSession

        sig = inspect.signature(HostSession.run)
        assert sig.parameters["timeout"].default == DEFAULT_COMMAND_TIMEOUT
        assert sig.parameters["timeout"].annotation in (float, "float")

    @pytest.mark.asyncio
    async def test_rejects_a_negative_timeout(self):
        from otto.host.session import HostSession

        session = HostSession.__new__(HostSession)
        with pytest.raises(ValueError, match="must be >= 0"):
            await session.run("echo hi", timeout=-5)


class TestExecLogsCommandExactlyOnce:
    """`exec()` used to log the command BEFORE its route match. The command must
    reach `_log_command` exactly ONCE per call: a stale pre-match log would
    double it, and dropping it would silence the pooled route.
    """

    def _mgr(self, conn, logged: list[tuple[str, LogMode]]) -> SessionManager:
        return session_manager(
            connections=conn,
            session_factory=_StubExecSession,
            log_command=lambda cmd, mode: logged.append((cmd, mode)),
            host_id="h",
        )

    @pytest.mark.asyncio
    async def test_pooled_route_logs_once(self):
        logged: list[tuple[str, LogMode]] = []
        conn = SimpleNamespace(
            credentials=("alice", SecretStr("pw")),
            login_target="alice",
            proxy_hops=[],
            term="telnet",
        )

        await self._mgr(conn, logged).exec_pooled(cmd="id", timeout=10.0, log=LogMode.NORMAL)

        assert logged == [("id", LogMode.NORMAL)]


class TestLocalExecKeepsTheCommandOutputContract:
    """A local exec's ``value`` is the command-output contract's
    (docs/architecture/utilities/results.md, ``command-output-contract``), row by
    row. Local exec used to ``rstrip()`` every line, dropping trailing spaces,
    tabs and the program's own ``\\r``.
    """

    @pytest.mark.parametrize("case", EXACT_OUTPUT_CASES, ids=lambda c: c.id)
    @pytest.mark.asyncio
    async def test_local_exec(self, case: OutputCase) -> None:
        host = LocalHost(log=LogMode.QUIET)
        try:
            result = await host.exec(case.command)
        finally:
            await host.close()

        assert result.output == case.value
        assert result.retcode == case.retcode

    @pytest.mark.asyncio
    async def test_ssh_shell_session_decodes_like_the_exec_channel(self) -> None:
        """The ssh shell session's channel is decoded the same way: an invalid byte is replaced.

        The channel carries bytes, and the session's reader decodes them with
        otto's one output decoder."""
        chunks = [b"\xff\n"]

        async def read(_n: int) -> bytes:
            return chunks.pop(0) if chunks else b""

        process = SimpleNamespace(stdout=SimpleNamespace(read=read))
        conn = SimpleNamespace(create_process=AsyncMock(return_value=process))
        session = SshSession(conn)

        await session.open_transport()

        assert conn.create_process.await_args.kwargs.get("encoding") is None
        assert await session.read_transport_until(pattern=re.compile("\n")) == "�\n"


# ---------------------------------------------------------------------------
# Console term: session dispatch, single-client refusal, failure context
# ---------------------------------------------------------------------------

from otto.host.console import ConsoleClient
from otto.host.errors import ConsoleError
from otto.host.options import ConsoleOptions
from otto.host.session import TelnetSession
from otto.host.telnet import ReadGate
from tests.unit.host._telnet_fakes import fake_stream, stream_client


async def _noop(*a, **k): ...


def _console_connections(client) -> SimpleNamespace:
    """A console-term connections fake: ``console()`` hands back *client*, already logged in."""

    async def console():
        conn.console_dials += 1
        return client

    conn = SimpleNamespace(
        term="console",
        console_options=ConsoleOptions(server="test1", port=4001, dial="ssh"),
        console=console,
        console_client=client,
        credentials=("test", "s3cret"),
        login_target="test",
        proxy_hops=[],
        console_dials=0,
    )
    return conn


@pytest.fixture
def fake_console_connections() -> SimpleNamespace:
    client = SimpleNamespace(
        reader=object(),
        writer=MagicMock(),
        options=ConsoleOptions(server="test1", port=4001, dial="ssh"),
        logged_in=True,
        owes_logout=True,
        read_gate=ReadGate(),
    )
    return _console_connections(client)


@pytest.mark.asyncio
async def test_console_term_builds_a_telnet_session_over_the_console_client(
    fake_console_connections,
):
    mgr = session_manager(
        connections=fake_console_connections,
        name="test2",
        log_command=lambda *_: None,
        log_output=lambda *_: None,
    )
    session = await mgr._build_session()
    assert isinstance(session, TelnetSession)
    assert session.console_client is fake_console_connections.console_client
    assert session._reader is fake_console_connections.console_client.reader
    assert session._writer is fake_console_connections.console_client.writer
    assert "console test1:4001" in session._failure_context


@pytest.mark.asyncio
async def test_named_sessions_are_refused_on_a_console_term(fake_console_connections):
    mgr = session_manager(
        connections=fake_console_connections,
        name="test2",
        log_command=lambda *_: None,
        log_output=lambda *_: None,
    )
    with pytest.raises(ConsoleError, match=r"single-client.*named sessions") as exc_info:
        await mgr.open_session(name="aux")
    assert str(exc_info.value).startswith("test2: ")
    assert fake_console_connections.console_dials == 0, "refused by name, never dialled"


@pytest.mark.asyncio
async def test_the_pool_is_never_built_on_a_console_term_and_exec_still_succeeds(
    fake_console_connections,
):
    """exec on a console is one command on the default session: no pool, no second dial."""
    mgr = session_manager(
        connections=fake_console_connections,
        name="test2",
        log_command=lambda *_: None,
        log_output=lambda *_: None,
    )
    ran: list[str] = []

    async def run_cmd(cmd, **_kw):
        ran.append(cmd)
        return CommandResult(status=Status.Success, output="test", command=cmd, retcode=0)

    mgr._session = SimpleNamespace(
        alive=True,
        echoes=False,
        reads_a_terminal=True,
        _frame=None,
        current_user="test",
        run_cmd=run_cmd,
        _refuse_untypable=lambda *, cmd, host: None,
    )
    result = await mgr.exec_on_default_session(cmd="id -un", timeout=10.0, log=LogMode.NORMAL)

    assert (result.output, result.retcode, ran) == ("test", 0, ["id -un"])
    assert idle_exec_sessions(mgr) == []
    assert mgr._exec_pool_count == 0
    assert mgr._named_sessions == {}
    assert fake_console_connections.console_dials == 0, "exec rode the session already open"


@pytest.mark.asyncio
async def test_the_exec_pool_backstop_still_refuses_on_a_console_term(fake_console_connections):
    """exec never asks for a pool session on a console; if anything did, it is refused."""
    mgr = session_manager(
        connections=fake_console_connections,
        name="test2",
        log_command=lambda *_: None,
        log_output=lambda *_: None,
    )
    with pytest.raises(ConsoleError, match=r"single-client.*named sessions"):
        await mgr._acquire_exec_session(user=None)
    assert fake_console_connections.console_dials == 0


@pytest.mark.asyncio
async def test_failed_handshake_names_the_console(monkeypatch):
    reader, writer = object(), object()
    session = TelnetSession(
        reader=reader,
        writer=writer,
        client=stream_client(reader, writer),
        failure_context="console test1:4001 (dial=ssh)",
    )
    monkeypatch.setattr(session, "close", _noop)
    with pytest.raises(ConnectionError, match=r"console test1:4001 \(dial=ssh\)"):
        await session._fail_init()


class _ByteStreamTelnetReader:
    """A telnetlib3 reader over a byte stream that arrives in the given feeds.

    ``readuntil_pattern`` matches *bytes*, as telnetlib3's does, and consumes
    exactly through the match (nothing, for an empty match); ``read`` hands
    out up to *n* buffered bytes, ``b""`` at EOF. A feed arrives only when a
    read needs more, the way a later TCP segment does. Past the last feed the
    stream is at EOF.
    """

    def __init__(self, feeds: list[bytes]) -> None:
        self._feeds = feeds
        self._buffer = b""

    def _arrive(self) -> bool:
        if not self._feeds:
            return False
        self._buffer += self._feeds.pop(0)
        return True

    async def readuntil_pattern(self, pattern: "re.Pattern[bytes]") -> bytes:
        while (match := pattern.search(self._buffer)) is None:
            if not self._arrive():
                partial, self._buffer = self._buffer, b""
                raise asyncio.IncompleteReadError(partial, None)
        data, self._buffer = self._buffer[: match.end()], self._buffer[match.end() :]
        return data

    async def read(self, n: int) -> bytes:
        if not self._buffer:
            self._arrive()
        data, self._buffer = self._buffer[:n], self._buffer[n:]
        return data


_E_ACUTE = "\N{LATIN SMALL LETTER E WITH ACUTE}"


@pytest.mark.asyncio
async def test_telnet_read_returns_the_whole_match_when_it_ends_inside_a_character():
    """A byte pattern can match on a character's first byte (``.`` matches one
    byte), ending the read mid-``é``; the read waits for the rest of it, so the
    text holds the whole match — the next read does not start on its tail."""
    session = _telnet_session(_ByteStreamTelnetReader([b"Code: \xc3", b"\xa9", b"\n$ "]))

    assert await session.read_transport_until(pattern=re.compile("Code: .")) == f"Code: {_E_ACUTE}"
    assert await session.read_transport_until(pattern=re.compile("\n")) == "\n"


def _telnet_session(reader: object, writer: object = None) -> TelnetSession:
    """A TelnetSession over *reader*/*writer*, on a client holding the same streams."""
    writer = object() if writer is None else writer
    return TelnetSession(reader=reader, writer=writer, client=stream_client(reader, writer))


def _ready_telnet_session(feeds: list[bytes]) -> TelnetSession:
    """A TelnetSession past its handshake, so ``expect()`` reads straight away."""
    session = _telnet_session(_ByteStreamTelnetReader(feeds))
    session._initialized = True
    session._alive = True
    return session


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("stream", "rest"),
    [
        # A lead byte, then a byte that is no continuation at all.
        (b"Code: \xc3\n$ ", "\n"),
        # A lead byte, then a continuation byte this lead cannot take
        # (``\xe0`` needs ``\xa0``-``\xbf``): it is the next read's U+FFFD.
        (b"Code: \xe0\x80\n$ ", "\ufffd\n"),
    ],
)
async def test_telnet_expect_ending_on_an_invalid_sequence_leaves_the_next_byte_unread(
    stream, rest
):
    """When the byte after the matched lead byte cannot continue its character,
    the match ends in U+FFFD and that byte stays unread: the next expect sees it."""
    session = _ready_telnet_session([stream])

    assert await session.expect("Code: .", timeout=1) == "Code: \ufffd"
    assert await session.expect("\n", timeout=1) == rest


@pytest.mark.asyncio
async def test_telnet_read_ending_inside_a_character_at_end_of_stream_shows_a_replacement():
    session = _telnet_session(_ByteStreamTelnetReader([b"Code: \xe2\x82"]))

    assert await session.read_transport_until(pattern=re.compile("Code: .")) == "Code: \ufffd"


class _UnreadConsole:
    """A console reader holding output no handshake read ever matched.

    What telnetlib3 leaves behind when a ``readuntil_pattern`` is cancelled by
    its timeout: the bytes stay buffered, unread. ``read()`` hands them out and
    then goes silent (blocks), exactly as a console at a prompt does.
    """

    def __init__(self, data: bytes) -> None:
        self._data = data

    async def readuntil_pattern(self, pattern):
        await asyncio.Event().wait()  # the READY marker never comes back

    async def read(self, n: int) -> bytes:
        if self._data:
            chunk, self._data = self._data[:n], self._data[n:]
            return chunk
        await asyncio.Event().wait()
        return b""


def _console_client(
    output: bytes,
    *,
    login: bool = True,
    password: str = "s3cret",  # noqa: S107 — a fake, test-only password
) -> ConsoleClient:
    """A real ConsoleClient over a fake line that shows *output*, as if it had just logged in.

    With ``login=False`` it is a client that never typed a password (an RTOS
    shell, a raw landing) — the Zephyr shape the handshake retry exists for.
    """
    client = ConsoleClient(
        host="localhost",
        port=40001,
        user="test",
        password=password,
        options=ConsoleOptions(
            server="test1",
            port=4001,
            dial="ssh",
            login=login,
            login_prompt=r"login: ?$",
            password_prompt=r"[Pp]assword: ?$",
            login_timeout=0.3,
        ),
        name="test2",
        server="test1",
    )
    client.reader = _UnreadConsole(output)
    client.writer = MagicMock(spec=["write", "close", "is_closing"])
    client.writer.is_closing.return_value = False
    client._logged_in = login
    return client


def _dialling_console_connections(make_client) -> SimpleNamespace:
    """Like :func:`_console_connections`, but every ``console()`` dials a FRESH client."""
    conn = _console_connections(None)

    async def console():
        conn.console_dials += 1
        conn.console_client = make_client()
        return conn.console_client

    conn.console = console
    return conn


_CONSOLE_CONTEXT = (
    "console test1:4001 (dial=ssh); a login prompt in the output means the login was refused"
)


def _console_session(client: ConsoleClient) -> TelnetSession:
    session = TelnetSession(
        client.reader,
        client.writer,
        console_client=client,
        failure_context=_CONSOLE_CONTEXT,
    )
    session._init_timeout = 0.05
    session._init_probe_interval = 0.01
    return session


class TestConsoleHandshakeFailure:
    """A console handshake that never confirms names the console, and a refused login as such."""

    @pytest.mark.asyncio
    async def test_output_ending_at_the_login_prompt_says_the_login_was_refused(self, monkeypatch):
        client = _console_client(b"Password: \r\n\r\nLogin incorrect\r\n\x1b[0mtest2 login: ")
        monkeypatch.setattr(client, "logout", AsyncMock())
        session = _console_session(client)

        with pytest.raises(ConsoleError) as exc_info:
            await session._ensure_initialized()

        message = str(exc_info.value)
        assert message == "test2: console test1:4001 (dial=ssh) login refused for 'test'"
        assert "s3cret" not in message
        assert session.alive is False

    @pytest.mark.asyncio
    async def test_output_ending_elsewhere_keeps_the_generic_message_with_the_console_named(
        self, monkeypatch
    ):
        client = _console_client(b"Last login: Thu Sep 24\r\nwelcome to test2\r\n")
        monkeypatch.setattr(client, "logout", AsyncMock())
        session = _console_session(client)

        with pytest.raises(ConnectionError) as exc_info:
            await session._ensure_initialized()

        message = str(exc_info.value)
        assert not isinstance(exc_info.value, ConsoleError)
        assert "never became ready" in message
        seen = repr("Last login: Thu Sep 24\r\nwelcome to test2\r\n")
        assert message.endswith(f"[{_CONSOLE_CONTEXT}] Seen: {seen}."), message
        assert "s3cret" not in message

    @pytest.mark.asyncio
    async def test_output_parked_at_the_password_prompt_says_the_login_was_refused(
        self, monkeypatch
    ):
        """login(1) reads the resent probes as a username, so a refusal can end at Password:."""
        client = _console_client(
            b"Login incorrect\r\ntest2 login: stty -echo; echo; echo X\r\nPassword: "
        )
        monkeypatch.setattr(client, "logout", AsyncMock())
        session = _console_session(client)

        with pytest.raises(ConsoleError) as exc_info:
            await session._ensure_initialized()

        assert (
            str(exc_info.value) == "test2: console test1:4001 (dial=ssh) login refused for 'test'"
        )

    @pytest.mark.asyncio
    async def test_a_failed_handshake_releases_the_console_exactly_once(self, monkeypatch):
        """Teardown runs the client's close once, even through the manager.

        A refused login started no shell, so the close owes no logout and
        types nothing; it only releases the line. A refused login is not a
        handshake race either, so the manager does not dial the console again
        to retry it (that would type the password again).
        """
        client = _console_client(b"Login incorrect\r\ntest2 login: ")
        writer = client.writer
        logout_spy = AsyncMock()
        monkeypatch.setattr(client, "logout", logout_spy)
        conn = _console_connections(client)
        mgr = session_manager(
            connections=conn,
            name="test2",
            init_timeout=0.05,
            retry_backoff=0,
        )
        monkeypatch.setattr(TelnetSession, "_init_probe_interval", 0.01)

        with pytest.raises(ConsoleError, match="login refused for 'test'"):
            await mgr._ensure_session()

        logout_spy.assert_not_awaited()
        writer.close.assert_called_once()
        assert client.writer is None, "the console client released its transport"
        assert conn.console_dials == 1, "a refused login must not be retried"


class TestConsoleHandshakeRetry:
    """A generic handshake failure is retried once — unless otto typed a password to get there."""

    @pytest.mark.asyncio
    async def test_a_logged_in_console_is_not_retried(self, monkeypatch):
        """A retry re-runs the login: the password would be typed into the line a second time."""
        conn = _dialling_console_connections(lambda: _console_client(b"welcome to test2\r\n"))
        mgr = session_manager(
            connections=conn,
            name="test2",
            init_timeout=0.05,
            retry_backoff=0,
        )
        monkeypatch.setattr(TelnetSession, "_init_probe_interval", 0.01)
        monkeypatch.setattr(ConsoleClient, "logout", AsyncMock())

        with pytest.raises(ConnectionError, match="never became ready"):
            await mgr._ensure_session()

        assert conn.console_dials == 1

    @pytest.mark.asyncio
    async def test_a_console_without_a_login_keeps_its_one_retry(self, monkeypatch):
        """The control: a login=False console (Zephyr's slot race) is still retried once."""
        conn = _dialling_console_connections(lambda: _console_client(b"uart:~$ ", login=False))
        mgr = session_manager(
            connections=conn,
            name="test2",
            init_timeout=0.05,
            retry_backoff=0,
        )
        monkeypatch.setattr(TelnetSession, "_init_probe_interval", 0.01)

        with pytest.raises(ConnectionError, match="never became ready"):
            await mgr._ensure_session()

        assert conn.console_dials == 2


@pytest.mark.asyncio
async def test_an_echoed_password_never_reaches_the_handshake_message(monkeypatch):
    client = _console_client(b"s3cret\r\nbash: s3cret: command not found\r\n$ ")
    monkeypatch.setattr(client, "logout", AsyncMock())
    session = _console_session(client)

    with pytest.raises(ConnectionError) as exc_info:
        await session._ensure_initialized()

    message = str(exc_info.value)
    assert "s3cret" not in message
    assert "***" in message


class TestOpenBudget:
    """How long opening the default session can take to report a shell that never became ready."""

    def test_two_attempts_of_connect_deadline_and_release_and_the_backoff(self):
        conn = MagicMock()
        conn.connect_allowance.return_value = 3.0
        conn.release_allowance.return_value = 2.0
        conn.keeps_console_shell.return_value = False
        mgr = session_manager(
            connections=conn,
            name="h",
            init_timeout=4.0,
            retry_backoff=1.0,
        )
        assert mgr.open_budget() == 2 * (3.0 + 4.0 + 2.0) + 1.0
        conn.connect_allowance.assert_called_once_with(term=None)
        conn.release_allowance.assert_called_once_with(term=None)

    def test_a_term_that_is_not_retried_counts_one_attempt_and_no_pause(self):
        conn = MagicMock()
        conn.connect_allowance.return_value = 3.0
        conn.release_allowance.return_value = 0.0
        conn.retries_failed_open.return_value = False
        conn.keeps_console_shell.return_value = False
        mgr = session_manager(
            connections=conn,
            name="h",
            init_timeout=4.0,
            retry_backoff=1.0,
        )
        assert mgr.open_budget(term="console") == 3.0 + 4.0
        conn.retries_failed_open.assert_called_once_with(term="console")

    def test_a_one_client_telnet_line_is_budgeted_one_attempt(self):
        """The budget reads the rule through a real connection manager (#1375)."""
        from otto.host.connections import ConnectionManager
        from otto.host.options import TelnetOptions

        def budget(single_client: bool) -> tuple[float, float]:
            conns = ConnectionManager(
                ip="10.0.0.1",
                creds=[Cred(login="u", password="p")],
                term="telnet",
                name="h",
                host_id="h",
                telnet_options=TelnetOptions(single_client_console=single_client),
            )
            mgr = session_manager(connections=conns, name="h", init_timeout=4.0, retry_backoff=1.0)
            attempt = conns.connect_allowance() + 4.0 + conns.release_allowance()
            return mgr.open_budget(), attempt

        total, attempt = budget(single_client=True)
        assert total == attempt
        total, attempt = budget(single_client=False)
        assert total == 2 * attempt + 1.0

    def test_a_named_term_is_asked_for_its_own_connect_and_release_waits(self):
        conn = MagicMock()
        conn.connect_allowance.return_value = 0.0
        conn.release_allowance.return_value = 0.0
        session_manager(connections=conn, name="h").open_budget(term="telnet")
        conn.connect_allowance.assert_called_once_with(term="telnet")
        conn.release_allowance.assert_called_once_with(term="telnet")

    @pytest.mark.parametrize("keeps", [False, True], ids=["logs-in-and-out", "keeps-its-shell"])
    def test_open_budget_counts_the_work_shell_where_the_console_keeps_its_shell(
        self, keeps, monkeypatch
    ):
        # The work shell's two waits: the entry proof's resync deadline and
        # the readiness deadline of the handshake typed in the work shell.
        monkeypatch.setattr(login_proxy, "RESYNC_DEADLINE", 5.0)
        conn = MagicMock()
        conn.connect_allowance.return_value = 3.0
        conn.release_allowance.return_value = 2.0
        conn.keeps_console_shell.return_value = keeps
        mgr = session_manager(
            connections=conn,
            name="h",
            init_timeout=4.0,
            retry_backoff=1.0,
        )
        work = 5.0 + 4.0 if keeps else 0.0
        assert mgr.open_budget(term="console") == 2 * (3.0 + 4.0 + work + 2.0) + 1.0
        conn.keeps_console_shell.assert_called_once_with(term="console")

    @pytest.mark.parametrize(
        ("command_frame", "landing_frame", "counted"),
        [
            (ZephyrFrame(), None, False),
            (ZephyrFrame(), RawFrame(), False),
            (None, RawFrame(), True),
            (ZephyrFrame(), BashFrame(), True),
        ],
        ids=["zephyr", "raw-landing-then-zephyr", "raw-landing-then-bash", "bash-landing"],
    )
    def test_open_budget_counts_the_work_shell_only_where_a_frame_offers_one(
        self, command_frame, landing_frame, counted, monkeypatch
    ):
        """A console that keeps its shell counts the work shell only where its frames offer one."""
        monkeypatch.setattr(login_proxy, "RESYNC_DEADLINE", 5.0)
        conn = MagicMock()
        conn.connect_allowance.return_value = 3.0
        conn.release_allowance.return_value = 2.0
        conn.retries_failed_open.return_value = False
        conn.keeps_console_shell.return_value = True
        mgr = session_manager(
            connections=conn,
            name="h",
            init_timeout=4.0,
            command_frame=command_frame,
            landing_frame=landing_frame,
        )
        work = 5.0 + 4.0 if counted else 0.0
        assert mgr.open_budget(term="console") == 3.0 + 4.0 + work + 2.0

    def test_no_override_uses_the_class_default(self, monkeypatch):
        # The class attribute is what a session without an override waits,
        # and the seam tests patch, so the budget follows it.
        monkeypatch.setattr(ShellSession, "_init_timeout", 7.0)
        mgr = session_manager(name="h", retry_backoff=0.5)
        assert mgr.open_budget() == 2 * 7.0 + 0.5

    def test_the_dialects_single_client_flag_adds_nothing(self):
        # Whether a release drains is the client's decision, read from the
        # connection options (ConnectionManager.release_allowance); the
        # frame's flag is diagnostic only.
        mgr = session_manager(
            name="h",
            init_timeout=4.0,
            retry_backoff=1.0,
            command_frame=ZephyrFrame(),
        )
        assert mgr.open_budget() == 2 * 4.0 + 1.0

    def test_open_budget_counts_release_allowance_for_console(self):
        # A unix host on its console term: the default frame sets no
        # single-client flag, yet every failed attempt's close drains the
        # line, so the attempt counts that budget.
        from otto.host.connections import ConnectionManager
        from otto.host.telnet import CONSOLE_QUIESCE_BUDGET
        from otto.models.base import Cred

        conns = ConnectionManager(
            ip="10.0.0.1",
            creds=[Cred(login="u", password="p")],
            term="console",
            name="h",
            host_id="h",
            console_options=ConsoleOptions(server="s", port=1),
        )
        mgr = session_manager(
            connections=conns,
            name="h",
            init_timeout=4.0,
            retry_backoff=1.0,
        )
        frame = mgr._session_frame
        assert frame is None or not frame.single_client_console
        assert mgr.open_budget(term="console") == (
            conns.connect_allowance(term="console") + 4.0 + CONSOLE_QUIESCE_BUDGET
        )


@pytest.mark.asyncio
async def test_a_refused_work_shell_is_never_retried():
    """A work shell the proof did not find is a ConsoleError: the open is not rebuilt."""
    from otto.host.errors import ConsoleError
    from tests.unit.host.test_terminal_restore import _session_on

    built: list[ShellSession] = []

    def factory() -> ShellSession:
        session, _events = _session_on(console=True, record=None, owes_logout=False, owns=False)
        built.append(session)
        return session

    mgr = session_manager(name="h", session_factory=factory, retry_backoff=0)
    with pytest.raises(ConsoleError, match="work shell refused"):
        await mgr._ensure_session()
    assert len(built) == 1


class TestInitTimeoutFromTheEnvironment:
    """``OTTO_INIT_TIMEOUT`` replaces the readiness default for every session without its own."""

    def test_unset_or_empty_keeps_the_class_default(self, monkeypatch):
        assert resolve_init_timeout(None) is None
        monkeypatch.setenv(INIT_TIMEOUT_ENV_VAR, " ")
        assert resolve_init_timeout(None) is None
        assert MockSession()._init_timeout == ShellSession._init_timeout

    def test_a_set_value_becomes_the_session_deadline(self, monkeypatch):
        monkeypatch.setenv(INIT_TIMEOUT_ENV_VAR, "30")
        assert MockSession()._init_timeout == 30.0

    def test_the_open_budget_uses_it(self, monkeypatch):
        monkeypatch.setenv(INIT_TIMEOUT_ENV_VAR, "30")
        assert session_manager(name="h", retry_backoff=1.0).open_budget() == 2 * 30.0 + 1.0

    def test_it_replaces_a_family_default_and_a_host_value_beats_both(self, monkeypatch):
        assert resolve_init_timeout(None, 15.0) == 15.0
        monkeypatch.setenv(INIT_TIMEOUT_ENV_VAR, "30")
        assert resolve_init_timeout(None, 15.0) == 30.0
        assert resolve_init_timeout(4.0, 15.0) == 4.0
        mgr = session_manager(name="h", default_init_timeout=15.0, retry_backoff=1.0)
        assert mgr.open_budget() == 2 * 30.0 + 1.0

    @pytest.mark.asyncio
    async def test_factory_sessions_wait_what_the_budget_counts(self, monkeypatch):
        # A factory builds its session with no arguments, so the manager
        # must hand it the deadline it resolved, for default and named
        # sessions alike, or the budget sizes an open the session never waits.
        monkeypatch.setenv(INIT_TIMEOUT_ENV_VAR, "30")
        mgr = session_manager(
            name="h",
            session_factory=MockSession,
            init_timeout=4.0,
            retry_backoff=0,
        )
        assert (await mgr._build_session())._init_timeout == 4.0
        assert mgr._from_factory(MockSession)._init_timeout == 4.0
        assert mgr.open_budget() == 2 * 4.0
        family = session_manager(
            name="h",
            session_factory=MockSession,
            default_init_timeout=15.0,
        )
        assert (await family._build_session())._init_timeout == 30.0

    def test_an_explicit_deadline_beats_it(self, monkeypatch):
        monkeypatch.setenv(INIT_TIMEOUT_ENV_VAR, "30")
        assert resolve_init_timeout(4.0) == 4.0
        mgr = session_manager(name="h", init_timeout=4.0, retry_backoff=1.0)
        assert mgr.open_budget() == 2 * 4.0 + 1.0

    @pytest.mark.parametrize("raw", ["abc", "30s", "0", "-1", "inf", "nan"])
    def test_an_unusable_value_is_refused_naming_the_variable(self, monkeypatch, raw):
        # A silent fall back to 10 s would defeat the lever it exists to be.
        monkeypatch.setenv(INIT_TIMEOUT_ENV_VAR, raw)
        with pytest.raises(OttoError, match=rf"^OTTO_INIT_TIMEOUT='{raw}' is not a number"):
            MockSession()

    @pytest.mark.asyncio
    async def test_an_unusable_value_is_refused_before_anything_dials(self, monkeypatch):
        # Refused after the connect, the connected client would be dropped
        # unclosed (and a console would already have typed the password).
        monkeypatch.setenv(INIT_TIMEOUT_ENV_VAR, "abc")
        conn = MagicMock()
        conn.term = "telnet"
        conn.telnet = AsyncMock()
        conn.ssh = AsyncMock()
        conn.console = AsyncMock()
        conn.telnet_target = AsyncMock()
        mgr = session_manager(connections=conn, name="h")
        with pytest.raises(OttoError, match="OTTO_INIT_TIMEOUT"):
            await mgr._open_transport_session(named=True)
        conn.telnet_target.assert_not_called()
        conn.telnet.assert_not_called()
        conn.ssh.assert_not_called()
        conn.console.assert_not_called()

    def test_the_suite_spares_it_from_the_otto_env_strip(self):
        # Stripped, a slow machine's lab sessions would silently wait 10 s.
        assert INIT_TIMEOUT_ENV_VAR in AMBIENT_OPT_INS

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("raised", "lands"), [("30", True), ("", False)])
    async def test_a_reply_after_ten_seconds_lands_only_under_a_raised_deadline(
        self, monkeypatch, raised, lands
    ):
        monkeypatch.setenv(INIT_TIMEOUT_ENV_VAR, raised)
        s = MockSession()
        await s.open_transport()
        with stepped_loop_clock() as clock:
            init = asyncio.ensure_future(s._ensure_initialized())

            async def written(count: int) -> None:
                while len(s.written) < count and not init.done():  # noqa: ASYNC110 — the mock sets no event to wait on
                    await asyncio.sleep(0)

            await asyncio.wait_for(written(1), 5)
            probes = len(s.written)
            clock.advance(15.0)  # past the 10 s default, short of a raised 30 s
            # The next probe goes out only while the deadline still holds.
            await asyncio.wait_for(written(probes + 1), 5)
            if not init.done():
                s.feed(handshake_reply(s._frame, s._ready_marker))
            if lands:
                # Answered after a resend: the handshake sends one closing probe
                # with markers of its own and reads up to its answer.
                await asyncio.wait_for(written(probes + 2), 5)
                closing = re.search(r"__OTTO_(\w+?)_\$", s.written[-1])
                assert closing is not None
                fresh = SessionMarkers.for_session(session_id=closing.group(1))
                s.feed(handshake_reply(s._frame, fresh.ready))
                await asyncio.wait_for(init, 5)
                assert s._initialized
            else:
                with pytest.raises(ConnectionError, match="never became ready"):
                    await asyncio.wait_for(init, 5)


class TestBridgeSetup:
    """`otto login`'s hook bridge gets a bundle the manager builds from its own session fields."""

    def test_no_hook_means_no_bridge_setup(self):
        assert session_manager(connections=MagicMock(), name="h")._bridge_setup() is None

    def test_the_bundle_carries_the_manager_fields(self):
        from otto.host.command_frame import BashFrame, RawFrame
        from otto.host.session_setup import SessionSetup

        creds = [Cred(login="admin", password="pw")]
        setup = SessionSetup(name="t-bridge")
        mgr = session_manager(
            connections=MagicMock(),
            name="h",
            creds=creds,
            init_timeout=33.0,
            session_setup=setup,
            landing_frame=RawFrame(),
        )
        got = mgr._bridge_setup()
        assert got is not None
        assert (got.setup, got.creds, got.init_timeout) == (setup, creds, 33.0)
        assert isinstance(got.landing_frame, RawFrame)
        # No command_frame declared: the hook hands over a bash shell.
        assert isinstance(got.target_frame, BashFrame)


def test_the_budget_and_the_console_session_read_one_retry_rule(monkeypatch):
    """``retries_failed_open`` (otto.host.telnet) is the one rule (#732, #1359).

    The budget needs the answer before any session exists; the session
    starts its own verdict from the same function. A rule that says "never"
    where the real one says "always" (a console that does not log in) shows
    in both, so neither restates it.
    """
    from otto.host import connections
    from otto.host import session as session_mod
    from otto.host.connections import ConnectionManager
    from otto.host.options import ConsoleOptions

    asked: list[tuple[str, bool]] = []

    def never(term, console_options=None, **_kw):
        asked.append((term, console_options.login))
        return False

    monkeypatch.setattr(connections, "telnet_retries_failed_open", never)
    monkeypatch.setattr(session_mod, "retries_failed_open", never)
    options = ConsoleOptions(server="s", port=1, login=False)
    conns = ConnectionManager(
        ip="10.0.0.1",
        creds=[Cred(login="u", password="p")],
        term="console",
        name="h",
        host_id="h",
        console_options=options,
    )
    client = SimpleNamespace(
        logged_in=False, owes_logout=False, read_gate=ReadGate(), options=options
    )
    session = TelnetSession(reader=object(), writer=object(), console_client=client)
    assert conns.retries_failed_open() is False
    assert session._retry_failed_handshake is False
    assert asked == [("console", False), ("console", False)]


@pytest.mark.parametrize("login", [True, False])
def test_a_console_client_that_logged_in_narrows_the_rule(login):
    """A ``login: false`` console may be retried; not once its client typed a password anyway."""
    from otto.host.options import ConsoleOptions

    options = ConsoleOptions(server="s", port=1, login=False)
    client = SimpleNamespace(logged_in=login, read_gate=ReadGate(), options=options)
    session = TelnetSession(reader=object(), writer=object(), console_client=client)
    assert session._retry_failed_handshake is (not login)


@pytest.mark.parametrize("single_client", [True, False])
def test_a_telnet_session_on_a_one_client_line_is_not_retried(single_client):
    """The session's own verdict is the rule's: no rebuild on a line that serves one client."""
    client = stream_client(None, None, single_client=single_client)
    session = TelnetSession(reader=object(), writer=object(), client=client)
    assert session._retry_failed_handshake is (not single_client)


@pytest.mark.parametrize(
    ("login", "logout"), [(True, True), (True, False), (False, True), (False, False)]
)
def test_whether_the_options_keep_the_console_shell_agrees_with_the_client(login, logout):
    """``keeps_console_shell`` and ``owes_logout`` are one rule: ``console_owes_logout``.

    The rule is a logout the options ask for, by a client that logged in. The
    options answer before any client exists, giving the rule the login they
    ask for; the client answers after its login, giving it its own. As
    ``connect()`` leaves it (logged in exactly when ``login`` is on), the two
    agree. A client a raw-landing hook logged in (``login`` off) owes a logout
    the options cannot foresee, and they count it as keeping the shell.
    """
    from otto.host.connections import ConnectionManager
    from otto.host.console import console_owes_logout

    options = ConsoleOptions(server="s", port=1, login=login, logout=logout)
    assert console_owes_logout(options, logged_in=True) is logout
    assert console_owes_logout(options, logged_in=False) is False
    conns = ConnectionManager(
        ip="10.0.0.1",
        creds=[Cred(login="u", password="p")],
        term="console",
        name="h",
        host_id="h",
        console_options=options,
    )
    client = ConsoleClient(host="localhost", port=1, user="u", password="p", options=options)
    for logged_in in (False, True):
        client._logged_in = logged_in
        assert client.owes_logout is console_owes_logout(options, logged_in=logged_in)
    assert conns.keeps_console_shell() is not console_owes_logout(options, logged_in=login)
    assert conns.keeps_console_shell(term="telnet") is False
    client._logged_in = login  # as connect() leaves it: login_sequence ran when login is on
    assert conns.keeps_console_shell() is not client.owes_logout
    if not login:
        # A hook's console_login() on a raw landing: the client now owes a
        # logout when logout is on, and the options, which cannot foresee
        # the hook, still count the shell as kept: an upper bound.
        client._logged_in = True
        assert client.owes_logout is logout
        assert conns.keeps_console_shell()


# --- A telnet session closes through its client, and reads through its gate ---


def _telnet_connections(client) -> SimpleNamespace:
    """A telnet-term connections fake: ``telnet()`` hands back the cached *client*."""
    return SimpleNamespace(term="telnet", telnet=AsyncMock(return_value=client))


def _recording_close(client, events: list[str]) -> None:
    """Record each call of *client*'s ``close()`` in *events*, then run the real one."""
    real = client.close

    async def close() -> None:
        events.append("client.close")
        await real()

    client.close = close


@pytest.mark.asyncio
async def test_default_telnet_session_close_goes_through_shared_client():
    """The default session shares the manager's cached client; closing it is that client's close.

    The writer is closed exactly once, by the client's release, never by the
    session itself.
    """

    events: list[str] = []
    reader, writer, _ = fake_stream(events)
    client = stream_client(reader, writer)
    _recording_close(client, events)
    mgr = session_manager(connections=_telnet_connections(client), name="h")
    session = await mgr._open_transport_session(named=False)

    await session.close()

    assert events == ["client.close", "close"]
    assert writer.closes == 1
    assert not session.alive


@pytest.mark.asyncio
async def test_needs_recovery_session_closes_the_same_way():
    """A session marked ``_needs_recovery`` records the identical close sequence."""

    sequences = []
    for needs_recovery in (False, True):
        events: list[str] = []
        reader, writer, _ = fake_stream(events)
        client = stream_client(reader, writer)
        _recording_close(client, events)
        session = TelnetSession(reader, writer, client=client)
        session._needs_recovery = needs_recovery
        await session.close()
        sequences.append(events)
    assert sequences[0] == sequences[1] == ["client.close", "close"]


class _GateProbeReader:
    """A reader whose ``readuntil_pattern`` records the gate's in-flight count at each call."""

    def __init__(self, feeds: list[bytes], gate: ReadGate) -> None:
        self._feeds = feeds
        self._gate = gate
        self.in_flight_seen: list[int] = []

    async def readuntil_pattern(self, pattern: "re.Pattern[bytes]") -> bytes:
        self.in_flight_seen.append(self._gate.in_flight)
        return self._feeds.pop(0)


@pytest.mark.asyncio
async def test_read_transport_until_gates_both_reads():
    """The match read and the ``finish_character`` read both run inside the gate."""
    writer = object()
    client = stream_client(None, writer)
    reader = _GateProbeReader([b"Code: \xc3", b"\xa9"], client._read_gate)
    client.reader = reader
    session = TelnetSession(reader, writer, client=client)

    assert await session.read_transport_until(pattern=re.compile("Code: .")) == f"Code: {_E_ACUTE}"
    assert reader.in_flight_seen == [1, 1]
    assert client._read_gate.in_flight == 0


@pytest.mark.asyncio
async def test_admitted_read_finishes_on_captured_reader():
    """A read admitted before the release's idle wait finishes with its data, then the wait ends."""

    class _HeldReader:
        def __init__(self) -> None:
            self.go = asyncio.Event()

        async def readuntil_pattern(self, pattern: "re.Pattern[bytes]") -> bytes:
            await self.go.wait()
            return b"done\n"

    reader, writer = _HeldReader(), object()
    client = stream_client(reader, writer)
    session = TelnetSession(reader, writer, client=client)
    gate = client._read_gate
    read = asyncio.ensure_future(session.read_transport_until(pattern=re.compile("\n")))
    await wait_for_async(
        lambda: gate.in_flight == 1, 1.0, interval=0.01, on_timeout="the read never entered"
    )
    loop = asyncio.get_running_loop()
    idle = asyncio.ensure_future(gate.wait_idle(loop.time() + 2.0))
    await asyncio.sleep(0.05)
    assert gate.closed
    assert not idle.done(), "the idle wait ended while an admitted read was still in flight"

    reader.go.set()

    assert await read == "done\n"
    assert await idle is True


def test_session_requires_exactly_one_client():
    """Every telnet session has exactly one closer: a telnet client or a console client."""
    reader, writer = object(), object()
    console = SimpleNamespace(
        logged_in=False, owes_logout=False, read_gate=ReadGate(), options=ConsoleOptions()
    )
    with pytest.raises(ValueError, match="exactly one"):
        TelnetSession(reader, writer)
    with pytest.raises(ValueError, match="exactly one"):
        TelnetSession(reader, writer, client=stream_client(reader, writer), console_client=console)


@pytest.mark.asyncio
async def test_each_production_session_shares_its_clients_gate():
    """Default, named (and exec-pool) and console sessions all borrow their client's gate."""

    # The default session: the manager's cached client.
    reader, writer, _ = fake_stream([])
    shared = stream_client(reader, writer)
    mgr = session_manager(connections=_telnet_connections(shared), name="h")
    default = await mgr._open_transport_session(named=False)
    assert default._read_gate is shared._read_gate

    # A named session (the exec pool's are named): the client it dials and owns.
    owned: list = []

    def _dial(*args, **kwargs):
        r, w, _ = fake_stream([])
        client = stream_client(r, w)
        client.connect = AsyncMock()
        owned.append(client)
        return client

    conn = SimpleNamespace(
        term="telnet",
        telnet_target=AsyncMock(return_value=SimpleNamespace(host="127.0.0.1", port=23)),
        credentials=("", None),
        _new_telnet_client=_dial,
    )
    named = await session_manager(connections=conn, name="h")._open_transport_session(named=True)
    assert named._read_gate is owned[0]._read_gate

    # The console: its client.
    console = _console_client(b"")
    on_console = await session_manager(
        connections=_console_connections(console), name="h"
    )._open_transport_session(named=False)
    assert on_console._read_gate is console._read_gate


_GENERIC_OPEN_FAILURE = (
    "shell never became ready after open — the transport connected but the shell never "
    "reached a prompt; the shell may never have started, or the login never completed "
    "(e.g. bad credentials)"
)


async def _failed_telnet_open(
    scripts: list[str], *, init_timeout: float | None = None, password: str | None = None
) -> ConnectionError:
    """Open a pooled session on a scripted telnet device whose every login fails; the error."""
    from tests._fixtures.loopback_servers import telnet_device

    async with telnet_device(scripts) as (port, _device):
        kwargs = {} if password is None else {"password": password}
        host = telnet_host(port, init_timeout=init_timeout, **kwargs)
        try:
            with pytest.raises(ConnectionError) as exc_info:
                await host.exec("echo hi")
        finally:
            await host.close()
    return exc_info.value


def _seen(message: str) -> str:
    """The excerpt a failure message quotes, unescaped."""
    import ast

    assert " Seen: " in message, message
    return ast.literal_eval(message.split(" Seen: ", 1)[1].removesuffix("."))


class TestTelnetOpenQuote:
    """A telnet open whose handshake fails says what the device sent."""

    @pytest.mark.asyncio
    @pytest.mark.timeout(60)
    async def test_a_failed_telnet_open_quotes_what_the_device_sent(self):
        """The device's ``Login incorrect`` is quoted; otto's own echoed probe lines are not."""
        message = str(await _failed_telnet_open(["refuse"]))
        assert message.startswith(_GENERIC_OPEN_FAILURE)
        assert "Login incorrect" in _seen(message)
        assert "__otto" not in message.lower(), message

    @pytest.mark.asyncio
    @pytest.mark.timeout(60)
    async def test_the_quote_includes_what_arrived_before_the_far_side_closed(self):
        """Text the read that met end of stream had gathered is in the excerpt."""
        message = str(await _failed_telnet_open(["hangup"]))
        assert "session limit reached" in _seen(message)

    @pytest.mark.asyncio
    @pytest.mark.timeout(60)
    async def test_the_quote_never_holds_the_password(self, caplog):
        """A discarded password is echoed by the device; no message, log or repr shows it."""
        import logging

        with caplog.at_level(logging.DEBUG):
            exc = await _failed_telnet_open(["discard"])
        message = str(exc)
        # Every check is a bool, so a failure never prints the message or the password.
        in_message = DEVICE_PASSWORD in message
        in_repr = DEVICE_PASSWORD in repr(exc)
        in_log = DEVICE_PASSWORD in caplog.text
        assert not in_message, "the message shows the password"
        assert not in_repr, "the exception's repr shows the password"
        assert not in_log, "a log line shows the password"
        masked = "***" in message
        quoted_the_refusal = "Login incorrect" in message
        assert masked, "the echoed password is not shown as its mask"
        assert quoted_the_refusal, "the refusal is not quoted"
        assert "rebuilding" in caplog.text, "the rebuild log line was not captured"

    @pytest.mark.asyncio
    @pytest.mark.timeout(60)
    async def test_a_shell_that_never_answers_is_quoted_from_what_no_read_took(self):
        """A probe that timed out leaves the device's ``$ `` unread; the quote holds it."""
        message = str(await _failed_telnet_open(["hold"], init_timeout=1.0))
        assert _seen(message).endswith("$ "), message
        assert "__otto" not in message.lower(), message

    @pytest.mark.asyncio
    @pytest.mark.timeout(60)
    async def test_the_quote_is_bounded_and_printable(self):
        """10,000 bytes with control characters: the console formatter's bound holds.

        The bound is ``_QUOTE_BYTES`` characters of the scrubbed text before
        ``repr`` escapes it; the escaped quote in the message is longer, and
        holds no raw control character.
        """
        from otto.host.console import _QUOTE_BYTES

        message = str(await _failed_telnet_open(["noise"]))
        excerpt = _seen(message)
        assert "line noise" in excerpt
        assert len(excerpt) <= _QUOTE_BYTES
        assert message.isprintable(), message

    @pytest.mark.asyncio
    @pytest.mark.timeout(60)
    async def test_a_failed_frame_entry_quotes_nothing_new(self, monkeypatch):
        """A handshake that fails in ``enter_frame`` keeps today's message, unread text or not."""
        from tests._fixtures.loopback_servers import telnet_device

        async with telnet_device(["accept"]) as (port, _device):
            host = telnet_host(port)
            try:
                session = await host._session_mgr._ensure_session()
                take_unread = session._take_unread

                async def unread_refusal() -> str:
                    return "Login incorrect\r\nlogin: " + await take_unread()

                monkeypatch.setattr(session, "_take_unread", unread_refusal)
                with pytest.raises(ConnectionError) as exc_info:
                    await session.enter_frame(frame=ZephyrFrame(), timeout=0.3)
            finally:
                await host.close()
        message = str(exc_info.value)
        assert message.startswith("shell never became ready after open"), message
        assert "Seen:" not in message, message


_CONTROL_PASSWORDS = [
    pytest.param("alpha\x1b[31mbeta", id="escape-sequence"),
    pytest.param("alpha\x01beta", id="control-character"),
]


def _password_forms(password: str) -> list[str]:
    """Every form a tty may echo *password* in: raw, ANSI-stripped, and ``^X`` (echoctl)."""
    from otto.host.console import strip_ansi

    caret = "".join(f"^{chr(ord(c) ^ 0x40)}" if ord(c) < 0x20 else c for c in password)
    return [password, strip_ansi(password), caret, "alphabeta", "beta"]


class TestAControlCharacterPasswordIsNeverQuoted:
    """A password holding a control character: the scrub cannot be proven, so nothing is quoted."""

    @pytest.mark.asyncio
    @pytest.mark.timeout(60)
    @pytest.mark.parametrize("script", ["discard", "discard-caret"])
    @pytest.mark.parametrize("password", _CONTROL_PASSWORDS)
    async def test_a_telnet_open_quotes_nothing(self, caplog, script, password):
        import logging

        with caplog.at_level(logging.DEBUG):
            exc = await _failed_telnet_open([script], password=password)
        texts = [str(exc), repr(exc), caplog.text]
        # Bools only, so a failure never prints a password form.
        leaked = any(form in text for form in _password_forms(password) for text in texts)
        quoted = "Seen:" in str(exc)
        rebuilt = "rebuilding" in caplog.text
        assert not leaked, "a form of the password reached the message, its repr or the log"
        assert not quoted, "a quote was made for a password the scrub cannot prove"
        assert rebuilt, "the rebuild log line was not captured"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("password", _CONTROL_PASSWORDS)
    async def test_a_console_failure_quotes_nothing(self, monkeypatch, password):
        """The console client's quote of the line follows the same rule."""
        from otto.host.console import strip_ansi

        caret = "".join(f"^{chr(ord(c) ^ 0x40)}" if ord(c) < 0x20 else c for c in password)
        line = f"{password}\r\n{caret}\r\nbash: {strip_ansi(password)}: command not found\r\n$ "
        client = _console_client(line.encode(), password=password)
        monkeypatch.setattr(client, "logout", AsyncMock())
        session = _console_session(client)

        with pytest.raises(ConnectionError) as exc_info:
            await session._ensure_initialized()

        texts = [str(exc_info.value), repr(exc_info.value)]
        leaked = any(form in text for form in _password_forms(password) for text in texts)
        quoted = "Seen:" in str(exc_info.value)
        assert not leaked, "a form of the password reached the message or its repr"
        assert not quoted, "a quote was made for a password the scrub cannot prove"

    @pytest.mark.asyncio
    @pytest.mark.timeout(60)
    async def test_an_ordinary_password_is_still_quoted_and_masked(self):
        from tests._fixtures.loopback_servers import DEVICE_PASSWORD

        message = str(await _failed_telnet_open(["discard"]))
        leaked = DEVICE_PASSWORD in message
        quoted = "Seen:" in message
        masked = "***" in message
        assert not leaked, "the message shows the password"
        assert quoted, "an ordinary password's failure is no longer quoted"
        assert masked, "the echoed password is not shown as its mask"


@pytest.mark.asyncio
async def test_early_exit_drains_a_milestone_that_loses_one_cancel():
    started = asyncio.Event()
    drained = asyncio.Event()

    async def milestone():
        started.set()
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            try:
                await asyncio.Future()
            finally:
                drained.set()

    async def early_exit():
        await started.wait()

    async def exercise():
        async with running_at(early_exit(), milestone(), cmd="early"):
            pytest.fail("command already ended")

    with pytest.raises(AssertionError, match="ended before"):
        await result_within(exercise(), LONG_DEADLINE)
    assert drained.is_set()


@pytest.mark.asyncio
async def test_a_command_stuck_after_clock_advance_is_drained(monkeypatch):
    from types import SimpleNamespace

    from tests.unit.host import _session_feed

    pending = asyncio.Future()
    session = SimpleNamespace(run_cmd=lambda **kwargs: pending)
    monkeypatch.setattr(_session_feed, "LONG_DEADLINE", 0)
    with pytest.raises(asyncio.TimeoutError):
        await _session_feed.run_cmd_expired_after(session, cmd="stuck")
    assert pending.cancelled()
