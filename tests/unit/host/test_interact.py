"""Unit tests for the interactive session bridge module.

These tests exercise the pure helpers (``_LineBuffer``)
directly, and the two pump coroutines plus the shared ``_run_bridge``
via protocol-agnostic fake write/read callables. The asyncssh and
telnetlib3 back-ends are not touched — the bridge is protocol-free by
design, so there is no need to fake either library here.
"""

from __future__ import annotations

import asyncio
import os
import re
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pydantic import SecretStr

from otto import lifecycle
from otto.host import interact
from otto.host.command_frame import RECOVER_SUFFIX
from otto.host.element import Element
from otto.host.interact import (
    _ESCAPE_BYTE,
    _BridgeProxyIO,
    _LineBuffer,
    _pump_remote_to_stdout,
    _pump_stdin_to_remote,
    _replay_proxy_hops,
    _run_bridge,
    _SessionLogFile,
)
from otto.host.login_proxy import (
    LOGIN_PROXIES,
    Cred,
    LoginProxyError,
    _resync_shell,
    register_login_proxy,
    run_proxy,
)
from otto.host.secret_wire import reveal_bytes
from otto.logger.formatters import display_text
from otto.logger.mode import LogMode
from tests._fixtures.fake_shell import probe_marker, replay

# ---------------------------------------------------------------------------
# _LineBuffer
# ---------------------------------------------------------------------------


class TestLineBuffer:
    def test_emits_on_newline(self):
        out: list[str] = []
        buf = _LineBuffer(out.append)
        buf.feed(b"hello\nworld")
        assert out == ["hello"]

    def test_flush_emits_residual(self):
        out: list[str] = []
        buf = _LineBuffer(out.append)
        buf.feed(b"partial")
        buf.flush()
        assert out == ["partial"]

    def test_multiple_lines_in_one_feed(self):
        out: list[str] = []
        buf = _LineBuffer(out.append)
        buf.feed(b"a\nb\nc\n")
        assert out == ["a", "b", "c"]

    def test_strips_ansi_and_carriage_return(self):
        out: list[str] = []
        buf = _LineBuffer(out.append)
        buf.feed(b"\x1b[1mbold\x1b[0m\r\n")
        assert out == ["bold"]

    def test_empty_lines_are_skipped(self):
        out: list[str] = []
        buf = _LineBuffer(out.append)
        buf.feed(b"\n\n")
        assert out == []

    def test_flush_is_idempotent_when_empty(self):
        out: list[str] = []
        buf = _LineBuffer(out.append)
        buf.flush()
        buf.flush()
        assert out == []

    def test_a_private_mode_escape_keeps_the_text_after_it(self):
        # Bash with bracketed paste on: ``ESC [ ? 2004 h`` before each prompt,
        # ``ESC [ ? 2004 l`` and a carriage return before each command's output.
        out: list[str] = []
        buf = _LineBuffer(out.append)
        buf.feed(b"\x1b[?2004hvagrant@test2:~$ printf '%s\\n' tok\r\n\x1b[?2004l\rtok\r\n")
        assert [display_text(line) for line in out] == [
            "vagrant@test2:~$ printf '%s\\n' tok",
            "tok",
        ]


# ---------------------------------------------------------------------------
# _SessionLogFile
# ---------------------------------------------------------------------------


class TestSessionLogFile:
    def test_write_line_emits_preamble_to_file(self, tmp_path: Path):
        log = _SessionLogFile(tmp_path / "session.log", host_name="router1")
        log.write_line("hello world")
        log.close()
        content = (tmp_path / "session.log").read_text()
        assert "hello world" in content
        assert "@router1 > |" in content

    @pytest.mark.parametrize(
        ("line", "shown"),
        [
            ("10%\r20%\r", ["10%", "20%"]),
            ("\r10%\r20%", ["10%", "20%"]),
            ("", [""]),
            ("\r", [""]),
        ],
    )
    def test_write_line_shows_each_carriage_return_segment_as_a_line(
        self, tmp_path: Path, line: str, shown: list[str]
    ):
        """``session.log`` is a sink: it shows a line as every other sink does."""
        log = _SessionLogFile(tmp_path / "session.log", host_name="router1")
        log.write_line(line)
        log.close()
        content = (tmp_path / "session.log").read_text()
        assert "\r" not in content
        assert [ln.partition("@router1 > | ")[2] for ln in content.splitlines()] == shown

    def test_write_marker_uses_bookend_preamble(self, tmp_path: Path):
        log = _SessionLogFile(tmp_path / "session.log", host_name="router1")
        log.write_marker("Entering interactive session")
        log.close()
        content = (tmp_path / "session.log").read_text()
        assert "Entering interactive session" in content
        assert "@router1   |" in content

    def test_unopenable_path_degrades_silently(self, tmp_path: Path):
        log = _SessionLogFile(tmp_path / "nonexistent-dir" / "session.log", host_name="h")
        log.write_line("should not raise")
        log.write_marker("should not raise")
        log.close()


# ---------------------------------------------------------------------------
# _pump_stdin_to_remote — escape-byte handling
# ---------------------------------------------------------------------------


class TestStdinPump:
    @pytest.mark.asyncio
    async def test_forwards_plain_chunks(self):
        queue: asyncio.Queue = asyncio.Queue()
        await queue.put(b"hello")
        await queue.put(b" world")
        await queue.put(None)  # EOF

        received: list[bytes] = []

        async def write(data: bytes) -> None:
            received.append(data)

        await _pump_stdin_to_remote(queue, write)
        assert received == [b"hello", b" world"]

    @pytest.mark.asyncio
    async def test_escape_byte_stops_pump(self):
        queue: asyncio.Queue = asyncio.Queue()
        await queue.put(b"abc" + bytes([_ESCAPE_BYTE]) + b"def")

        received: list[bytes] = []

        async def write(data: bytes) -> None:
            received.append(data)

        await _pump_stdin_to_remote(queue, write)
        # Pre-escape bytes are forwarded; escape + post-escape are dropped.
        assert received == [b"abc"]

    @pytest.mark.asyncio
    async def test_escape_byte_at_start_forwards_nothing(self):
        queue: asyncio.Queue = asyncio.Queue()
        await queue.put(bytes([_ESCAPE_BYTE]) + b"ignored")

        received: list[bytes] = []

        async def write(data: bytes) -> None:
            received.append(data)

        await _pump_stdin_to_remote(queue, write)
        assert received == []


# ---------------------------------------------------------------------------
# _pump_remote_to_stdout — terminal fidelity + line logging
# ---------------------------------------------------------------------------


class TestRemotePump:
    @pytest.mark.asyncio
    async def test_writes_raw_bytes_to_fd1_and_buffers_lines(self):
        # Scripted remote output across two reads, then EOF.
        chunks = [b"hello\n", b"world\n", b""]

        async def read() -> bytes:
            return chunks.pop(0)

        logged: list[str] = []
        buf = _LineBuffer(logged.append)

        with patch.object(interact.os, "write") as mock_write:
            await _pump_remote_to_stdout(read, buf)

        # Raw bytes reached fd 1 unchanged.
        written = b"".join(call.args[1] for call in mock_write.call_args_list)
        assert written == b"hello\nworld\n"
        # Lines captured.
        assert logged == ["hello", "world"]

    @pytest.mark.asyncio
    async def test_flushes_residual_on_eof(self):
        chunks = [b"trailing no newline", b""]

        async def read() -> bytes:
            return chunks.pop(0)

        logged: list[str] = []
        buf = _LineBuffer(logged.append)

        with patch.object(interact.os, "write"):
            await _pump_remote_to_stdout(read, buf)

        assert logged == ["trailing no newline"]

    @pytest.mark.asyncio
    async def test_broken_pipe_exits_cleanly(self):
        chunks = [b"hello\n"]  # no follow-up read; should exit on BrokenPipeError first

        async def read() -> bytes:
            return chunks.pop(0)

        logged: list[str] = []
        buf = _LineBuffer(logged.append)

        with patch.object(interact.os, "write", side_effect=BrokenPipeError()):
            await _pump_remote_to_stdout(read, buf)

        # Residual should still be flushed even on broken pipe.
        assert logged == ["hello"]


# ---------------------------------------------------------------------------
# _run_bridge — integration of the pumps with a fake protocol
# ---------------------------------------------------------------------------


class TestRunBridge:
    @pytest.mark.asyncio
    async def test_remote_eof_ends_session_and_logs(self):
        # Fake remote side: one line then EOF.
        remote_chunks = [b"welcome\n", b""]

        async def read_remote() -> bytes:
            return remote_chunks.pop(0)

        sent: list[bytes] = []

        async def write_remote(data: bytes) -> None:

            data = reveal_bytes(data)  # what the transport writes
            sent.append(data)

        logged: list[str] = []

        def on_line(line: str) -> None:
            logged.append(line)

        installed: list[bool] = []

        def install_sigwinch():
            installed.append(True)
            return lambda: installed.append(False)

        # Prevent the real stdin reader thread from touching fd 0 in CI.
        with (
            patch.object(interact, "_spawn_stdin_reader") as mock_reader,
            patch.object(interact, "_setup_raw_mode", return_value=None),
            patch.object(interact, "_restore_terminal"),
            patch.object(interact.sys, "stdin"),
            patch.object(interact.os, "write"),
        ):
            interact.sys.stdin.isatty = lambda: False
            interact.sys.stdin.fileno = lambda: 0
            # Fake reader future that never produces stdin input.
            mock_reader.return_value = asyncio.get_running_loop().create_future()
            mock_reader.return_value.set_result(None)

            await _run_bridge(
                write_remote=write_remote,
                read_remote=read_remote,
                install_sigwinch=install_sigwinch,
                on_output_line=on_line,
            )

        assert logged == ["welcome"]

    @pytest.mark.asyncio
    async def test_bridge_exit_uninstalls_sigwinch_and_joins_reader(self):
        """Graceful remote-EOF exit: the SIGWINCH uninstaller runs, the real
        stdin reader thread completes, and termios on the (PTY) stdin is
        restored — the three login/terminal state guarantees the chaos spec
        names and nothing previously asserted.

        fd 0 is dup2'd onto a PTY slave for the duration of this test so the
        reader thread's ``select.select([0], ...)`` genuinely blocks:
        ``_spawn_stdin_reader`` selects on the LITERAL fd 0 (not
        ``sys.stdin.fileno()``), and under plain pytest fd 0 is at EOF — the
        thread would self-exit on its very first poll regardless of whether
        the bridge ever joins it, making the join assertion below vacuous
        without this. The original fd 0 is restored in the ``finally``
        (saved via ``os.dup(0)`` first, closed once restored) so this test
        can't leak a broken fd 0 into the rest of the module.
        """
        import pty
        import termios

        remote_chunks = [b"welcome\n"]
        # Held open until the mid-bridge positive-control readings are taken
        # below, so the bridge can't race ahead and finish (remote EOF) before
        # we've proven the reader thread/raw-mode are genuinely still live.
        finish_remote = asyncio.Event()

        async def read_remote() -> bytes:
            if remote_chunks:
                return remote_chunks.pop(0)
            await finish_remote.wait()
            return b""

        async def write_remote(data: bytes) -> None:
            return None

        events: list[str] = []

        def install_sigwinch():
            events.append("installed")
            return lambda: events.append("uninstalled")

        real_spawn = interact._spawn_stdin_reader
        captured: list[asyncio.Future] = []

        def spying_spawn(loop, queue, shutdown):
            fut = real_spawn(loop, queue, shutdown)
            captured.append(fut)
            return fut

        master_fd, slave_fd = pty.openpty()
        saved_fd0 = os.dup(0)
        try:
            saved = termios.tcgetattr(slave_fd)
            os.dup2(slave_fd, 0)

            class _PtyStdin:
                def isatty(self) -> bool:
                    return True

                def fileno(self) -> int:
                    return 0

            with (
                patch.object(interact, "_spawn_stdin_reader", spying_spawn),
                patch.object(interact.sys, "stdin", _PtyStdin()),
                patch.object(interact.os, "write"),
            ):
                bridge_task = asyncio.create_task(
                    _run_bridge(
                        write_remote=write_remote,
                        read_remote=read_remote,
                        install_sigwinch=install_sigwinch,
                        on_output_line=lambda _line: None,
                    )
                )
                # Let the bridge actually start: raw mode engaged, reader
                # thread spawned and genuinely blocked in select() on the
                # real (dup2'd) fd 0, SIGWINCH installed.
                await asyncio.sleep(0.05)

                assert captured, "stdin reader thread never spawned"
                # POSITIVE CONTROL: the thread is actually alive, still
                # blocked in select() — proves the join assertion below is
                # not vacuous (a thread that had already self-exited on a
                # bogus EOF would show done() here too).
                assert not captured[0].done(), (
                    "stdin reader thread was not still blocked mid-bridge "
                    "-- the join assertion below would be vacuous"
                )
                # POSITIVE CONTROL: raw mode really is engaged mid-bridge —
                # proves the termios-restore assertion below is not vacuous.
                assert termios.tcgetattr(slave_fd) != saved, (
                    "raw mode was never engaged -- the termios-restore "
                    "assertion below would be vacuous"
                )

                # Now let remote EOF arrive so the bridge can wind down.
                finish_remote.set()
                await bridge_task

            assert events == ["installed", "uninstalled"], events
            assert captured, "stdin reader thread never spawned"
            # _run_bridge's finally already joined the reader thread
            # (shielded, bounded at 0.5s) before returning — assert this
            # IMMEDIATELY, no grace await and no polling: the property under
            # test is that the join already completed by the time
            # _run_bridge returned, not that it eventually completes.
            assert captured[0].done(), "stdin reader thread never joined"
            assert termios.tcgetattr(slave_fd) == saved, "termios not restored"
        finally:
            os.dup2(saved_fd0, 0)
            os.close(saved_fd0)
            os.close(master_fd)
            os.close(slave_fd)

    @pytest.mark.asyncio
    async def test_cancelled_bridge_still_uninstalls_and_joins(self):
        """A cancel mid-bridge (the SIGTERM-during-login shape after Plan 1's
        signal translation) takes the same finally: uninstall + join +
        restore all still happen, then the cancel propagates.

        fd 0 is dup2'd onto a PTY slave for the duration of this test so the
        reader thread's ``select.select([0], ...)`` genuinely blocks — see
        ``test_bridge_exit_uninstalls_sigwinch_and_joins_reader``'s docstring
        for why this is required (``_spawn_stdin_reader`` selects on the
        literal fd 0, which is at EOF under plain pytest). Restored in the
        ``finally``.

        A CancelledError unwind is exactly the "exceptional unwind" shape
        ``_force_restore_guard`` deliberately leaves its force-exit hook
        registered for (see its docstring) — harmless in production (the
        process exits right after) but, in-process here, a real leak into
        ``lifecycle._force_exit_hooks`` that would otherwise haunt whatever
        test happens to run next on this worker (mirroring the snapshot/
        restore ``test_interact_force_restore.py``'s own forced-unwind test
        already does for the same reason). Snapshot/truncate it too.
        """
        import pty
        import termios

        async def read_remote() -> bytes:
            # Never returns — mirrors a remote that's still connected when
            # the cancel lands.
            await asyncio.Event().wait()
            return b""  # pragma: no cover — unreachable, cancelled first

        async def write_remote(data: bytes) -> None:
            return None

        events: list[str] = []

        def install_sigwinch():
            events.append("installed")
            return lambda: events.append("uninstalled")

        real_spawn = interact._spawn_stdin_reader
        captured: list[asyncio.Future] = []

        def spying_spawn(loop, queue, shutdown):
            fut = real_spawn(loop, queue, shutdown)
            captured.append(fut)
            return fut

        master_fd, slave_fd = pty.openpty()
        saved_fd0 = os.dup(0)
        hooks_before = len(lifecycle._force_exit_hooks)
        try:
            saved = termios.tcgetattr(slave_fd)
            os.dup2(slave_fd, 0)

            class _PtyStdin:
                def isatty(self) -> bool:
                    return True

                def fileno(self) -> int:
                    return 0

            with (
                patch.object(interact, "_spawn_stdin_reader", spying_spawn),
                patch.object(interact.sys, "stdin", _PtyStdin()),
                patch.object(interact.os, "write"),
            ):
                task = asyncio.create_task(
                    _run_bridge(
                        write_remote=write_remote,
                        read_remote=read_remote,
                        install_sigwinch=install_sigwinch,
                        on_output_line=lambda _line: None,
                    )
                )
                # Let the bridge actually start: install SIGWINCH, spawn the
                # reader, and block inside asyncio.wait() on the two pumps.
                await asyncio.sleep(0.05)

                assert captured, "stdin reader thread never spawned"
                # POSITIVE CONTROL: the thread is actually alive, still
                # blocked in select() — proves the join assertion below is
                # not vacuous.
                assert not captured[0].done(), (
                    "stdin reader thread was not still blocked mid-bridge "
                    "-- the join assertion below would be vacuous"
                )
                # POSITIVE CONTROL: raw mode really is engaged mid-bridge —
                # proves the termios-restore assertion below is not vacuous.
                assert termios.tcgetattr(slave_fd) != saved, (
                    "raw mode was never engaged -- the termios-restore "
                    "assertion below would be vacuous"
                )

                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task

            assert events == ["installed", "uninstalled"], events

            # The reader thread's join happens inside _run_bridge's finally
            # (bounded at 0.5s) before the CancelledError re-propagates out
            # of `await task` above — assert this IMMEDIATELY, no grace await
            # and no polling: the property under test is that the join
            # already completed by the time `await task` raised.
            assert captured[0].done(), "stdin reader thread never joined"
            assert termios.tcgetattr(slave_fd) == saved, "termios not restored"
        finally:
            # _force_restore_guard deliberately leaves its force-exit hook
            # registered across this test's CancelledError unwind (see the
            # docstring above) -- truncate it back so this test can't
            # contaminate a later test's `lifecycle._force_exit_hooks`
            # assertions on a shared xdist worker.
            del lifecycle._force_exit_hooks[hooks_before:]
            os.dup2(saved_fd0, 0)
            os.close(saved_fd0)
            os.close(master_fd)
            os.close(slave_fd)


class _OverlapCountingReader:
    """A real ``asyncio.StreamReader`` that counts reads running at the same time.

    telnetlib3's reader raises "already waiting" on a second concurrent read,
    and so does asyncio's; counting them as well makes an overlap visible even
    where an error would be swallowed by a best-effort caller.
    """

    def __init__(self, events: list[str]) -> None:
        self.inner = asyncio.StreamReader()
        self.events = events
        self.active = 0
        self.overlaps = 0
        self.parked = asyncio.Event()

    async def read(self, n: int) -> bytes:
        self.active += 1
        if self.active > 1:
            self.overlaps += 1
        self.parked.set()
        try:
            data = await self.inner.read(n)
        finally:
            self.active -= 1
        self.events.append(f"read:{data.decode()}")
        return data


@pytest.mark.asyncio
async def test_bridge_cancelled_mid_read_leaves_no_pump_running(monkeypatch):
    """Ctrl-C during ``otto login`` lands while the remote pump is mid-read.

    The client is closed right after the bridge unwinds, and that close
    drains a single-client console by reading the same stream. A pump still
    parked in ``read()`` would collide with the drain ("already waiting") and
    turn a clean release into an abort, which is what wedges a Zephyr
    console. So both pumps must be finished by the time the bridge's
    cancellation reaches the caller.
    """
    from otto.host import telnet
    from tests.unit.host._telnet_fakes import fake_stream

    events: list[str] = []
    reader = _OverlapCountingReader(events)
    aborts: list[object] = []

    async def spy_abort(writer, transport, sock) -> None:
        aborts.append(transport)

    monkeypatch.setattr(telnet, "_abort_and_observe", spy_abort)
    registry_before = set(telnet._live_console_transports)

    async def write_remote(data: bytes) -> None:
        return None

    with (
        patch.object(interact, "_spawn_stdin_reader") as mock_reader,
        patch.object(interact, "_setup_raw_mode", return_value=None),
        patch.object(interact, "_restore_terminal"),
        patch.object(interact.sys, "stdin"),
        patch.object(interact.os, "write"),
    ):
        interact.sys.stdin.isatty = lambda: False
        interact.sys.stdin.fileno = lambda: 0
        mock_reader.return_value = asyncio.get_running_loop().create_future()
        mock_reader.return_value.set_result(None)

        bridge = asyncio.create_task(
            _run_bridge(
                write_remote=write_remote,
                read_remote=lambda: reader.read(4096),
                install_sigwinch=lambda: lambda: None,
                on_output_line=lambda _line: None,
            )
        )
        await asyncio.wait_for(reader.parked.wait(), timeout=2.0)
        assert reader.active == 1, "the remote pump never started its read"
        pump_names = {"_pump_stdin_to_remote", "_pump_remote_to_stdout"}
        pumps = [t for t in asyncio.all_tasks() if t.get_coro().__name__ in pump_names]
        assert len(pumps) == 2

        bridge.cancel()
        with pytest.raises(asyncio.CancelledError):
            await bridge

    assert all(p.done() for p in pumps), "a bridge pump outlived the bridge"
    assert reader.active == 0

    # The client's close now drains the same stream.
    _, writer, transport = fake_stream(events, reader)
    reader.inner.feed_data(b"trailing")
    try:
        await telnet.release_telnet_stream(
            reader, writer, transport, single_client=True, reads_idle=telnet.ReadGate()
        )
        assert events.index("read:trailing") < events.index("close")
        assert reader.overlaps == 0
        assert aborts == []
        assert transport not in telnet._live_console_transports
    finally:
        telnet._live_console_transports.clear()
        telnet._live_console_transports.update(registry_before)


@pytest.mark.asyncio
async def test_bridge_cancelled_while_joining_its_pumps_still_raises():
    """The caller's cancel during the pump join is never mistaken for a pump's own.

    The user leaves with the escape byte while the remote pump is parked in
    its read, so the bridge cancels the remote pump and waits for it to end.
    That pump takes extra turns to unwind. A cancel of the bridge landing in
    that wait is the caller's (Ctrl-C, a teardown deadline) and must reach
    the caller, and the pump must still be finished before it does, because
    the client close that follows reads the same stream.
    """
    parked = asyncio.Event()
    unwinding = asyncio.Event()
    hold = asyncio.Event()

    async def read_remote() -> bytes:
        parked.set()
        try:
            await asyncio.get_running_loop().create_future()
        finally:
            unwinding.set()
            await hold.wait()
        raise AssertionError("unreachable")

    async def write_remote(data: bytes) -> None:
        return None

    queues: list[asyncio.Queue] = []

    def spawn(loop, queue, shutdown):
        queues.append(queue)
        fut = loop.create_future()
        fut.set_result(None)
        return fut

    with (
        patch.object(interact, "_spawn_stdin_reader", side_effect=spawn),
        patch.object(interact, "_setup_raw_mode", return_value=None),
        patch.object(interact, "_restore_terminal"),
        patch.object(interact.sys, "stdin"),
        patch.object(interact.os, "write"),
    ):
        interact.sys.stdin.isatty = lambda: False
        interact.sys.stdin.fileno = lambda: 0

        bridge = asyncio.create_task(
            _run_bridge(
                write_remote=write_remote,
                read_remote=read_remote,
                install_sigwinch=lambda: lambda: None,
                on_output_line=lambda _line: None,
            )
        )
        await asyncio.wait_for(parked.wait(), timeout=2.0)
        pump_names = {"_pump_stdin_to_remote", "_pump_remote_to_stdout"}
        pumps = [t for t in asyncio.all_tasks() if t.get_coro().__name__ in pump_names]
        assert len(pumps) == 2

        queues[0].put_nowait(bytes([_ESCAPE_BYTE]))
        # The remote pump is unwinding its cancellation: the bridge is in its join.
        await asyncio.wait_for(unwinding.wait(), timeout=2.0)
        bridge.cancel()
        hold.set()
        with pytest.raises(asyncio.CancelledError):
            await bridge

    assert all(p.done() for p in pumps), "a bridge pump outlived the bridge"


# ---------------------------------------------------------------------------
# UnixHost.run_login dispatch — verifies CLI path reaches the right runner
# ---------------------------------------------------------------------------


class TestUnixHostLoginDispatch:
    @pytest.mark.asyncio
    async def test_ssh_dispatch_uses_cached_connection(self):
        from otto.host.unix_host import UnixHost

        host = UnixHost(
            ip="10.0.0.1",
            element=Element(name="router"),
            creds=[Cred(login="u", password="p")],
            term="ssh",
            log=LogMode.QUIET,
        )

        fake_conn = object()
        host._connections.ssh = AsyncMock(return_value=fake_conn)  # type: ignore[method-assign]

        with patch("otto.host.unix_host.run_ssh_login", new=AsyncMock()) as mock_ssh_login:
            await host.run_login()

        mock_ssh_login.assert_awaited_once()
        call_kwargs = mock_ssh_login.await_args.kwargs
        assert call_kwargs["conn"] is fake_conn
        assert call_kwargs["host_name"] == host.name
        await host.close()

    @pytest.mark.asyncio
    async def test_telnet_dispatch_builds_dedicated_interactive_client(self):
        from otto.host.unix_host import UnixHost

        host = UnixHost(
            ip="10.0.0.1",
            element=Element(name="router"),
            creds=[Cred(login="u", password="p")],
            term="telnet",
            log=LogMode.QUIET,
        )

        # Avoid the real TelnetClient; patch it at the import site.
        fake_client = AsyncMock()
        fake_client.connect = AsyncMock()
        fake_client.close = AsyncMock()
        with (
            patch("otto.host.connections.TelnetClient", return_value=fake_client) as mock_cls,
            patch("otto.host.unix_host.run_telnet_login", new=AsyncMock()) as mock_login,
        ):
            await host.run_login()

        # A fresh client was constructed with auto_window_resize=True.
        construct_kwargs = mock_cls.call_args.kwargs
        assert construct_kwargs["options"].auto_window_resize is True
        assert construct_kwargs["user"] == "u"
        assert construct_kwargs["password"] == SecretStr("p")

        fake_client.connect.assert_awaited_once_with(interactive=True)
        mock_login.assert_awaited_once()
        fake_client.close.assert_awaited_once()
        await host.close()


# ---------------------------------------------------------------------------
# Task 9: UnixHost.run_login(user=...) — resolve_chain + direct-cred guard
# ---------------------------------------------------------------------------


class TestUnixHostLoginUser:
    @pytest.mark.asyncio
    async def test_ssh_user_passes_resolved_hops_and_via_login(self):
        from otto.host.unix_host import UnixHost

        # login_target defaults to the first cred ("admin"); --user mysql
        # resolves through admin via a single su hop.
        host = UnixHost(
            ip="10.0.0.1",
            element=Element(name="router"),
            creds=[
                Cred(login="admin", password="hunter2"),
                Cred(login="mysql", password="sqlpw", proxy="su", via="admin"),
            ],
            term="ssh",
            log=LogMode.QUIET,
        )
        fake_conn = object()
        host._connections.ssh = AsyncMock(return_value=fake_conn)  # type: ignore[method-assign]

        with patch("otto.host.unix_host.run_ssh_login", new=AsyncMock()) as mock_ssh_login:
            await host.run_login(user="mysql")

        mock_ssh_login.assert_awaited_once()
        kwargs = mock_ssh_login.await_args.kwargs
        assert kwargs["conn"] is fake_conn
        assert kwargs["proxy_hops"] == [
            Cred(login="mysql", password="sqlpw", proxy="su", via="admin")
        ]
        assert kwargs["via_login"] == "admin"
        assert kwargs["host_id"] == host.name
        await host.close()

    @pytest.mark.asyncio
    async def test_ssh_user_mismatched_direct_login_raises(self):
        """--user resolving to a DIFFERENT direct login than the one the
        cached connection already authenticated as is out of scope — the
        connection can't be re-authenticated mid-session, so this must raise
        a clear LoginProxyError rather than silently proxying as the wrong
        account."""
        from otto.host.unix_host import UnixHost

        host = UnixHost(
            ip="10.0.0.1",
            element=Element(name="router"),
            creds=[
                Cred(login="other", password="op"),
                Cred(login="admin", password="ap"),
            ],
            term="ssh",
            log=LogMode.QUIET,
        )
        host._connections.ssh = AsyncMock(return_value=object())  # type: ignore[method-assign]

        with (
            patch("otto.host.unix_host.run_ssh_login", new=AsyncMock()) as mock_ssh_login,
            pytest.raises(LoginProxyError, match=r"other.*admin"),
        ):
            await host.run_login(user="admin")

        mock_ssh_login.assert_not_awaited()
        await host.close()

    @pytest.mark.asyncio
    async def test_telnet_user_passes_resolved_hops_and_via_login(self):
        from otto.host.unix_host import UnixHost

        host = UnixHost(
            ip="10.0.0.1",
            element=Element(name="router"),
            creds=[
                Cred(login="admin", password="hunter2"),
                Cred(login="mysql", password="sqlpw", proxy="su", via="admin"),
            ],
            term="telnet",
            log=LogMode.QUIET,
        )
        fake_client = AsyncMock()
        fake_client.connect = AsyncMock()
        fake_client.close = AsyncMock()
        with (
            patch("otto.host.connections.TelnetClient", return_value=fake_client),
            patch("otto.host.unix_host.run_telnet_login", new=AsyncMock()) as mock_login,
        ):
            await host.run_login(user="mysql")

        mock_login.assert_awaited_once()
        kwargs = mock_login.await_args.kwargs
        assert kwargs["proxy_hops"] == [
            Cred(login="mysql", password="sqlpw", proxy="su", via="admin")
        ]
        assert kwargs["via_login"] == "admin"
        assert kwargs["host_id"] == host.name
        fake_client.close.assert_awaited_once()
        await host.close()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("forwarded", [False, True], ids=["direct", "forwarded"])
    async def test_a_registered_term_logs_in_as_the_credential_it_checked(self, forwarded):
        """The credential of the host's own term, not the one scoped to telnet."""
        from otto.host.connections import (
            TERM_BACKENDS,
            ConnectionManager,
            register_term_backend,
        )
        from otto.host.unix_host import UnixHost

        class Radio(ConnectionManager):
            pass

        register_term_backend("radio", Radio, host_families=frozenset({"unix"}), authenticates=True)
        try:
            host = UnixHost(
                ip="10.0.0.1",
                element=Element(name="router"),
                creds=[
                    Cred(login="bob", password="bob-pw", protocols=["telnet"]),
                    Cred(login="alice", password="alice-pw", protocols=["radio"]),
                ],
                valid_terms=["radio"],
                term="radio",
                log=LogMode.QUIET,
            )
        finally:
            TERM_BACKENDS.unregister(name="radio")
        if forwarded:
            host._connections._hop = MagicMock(forward_port=AsyncMock(return_value=2323))
        fake_client = AsyncMock()
        with (
            patch("otto.host.connections.TelnetClient", return_value=fake_client) as built,
            patch("otto.host.unix_host.run_telnet_login", new=AsyncMock()) as mock_login,
        ):
            await host.run_login()

        assert built.call_args.args == (("localhost" if forwarded else "10.0.0.1"),)
        assert built.call_args.kwargs["user"] == "alice"
        assert built.call_args.kwargs["password"].get_secret_value() == "alice-pw"
        assert mock_login.await_args.kwargs["via_login"] == "alice"

    @pytest.mark.asyncio
    async def test_telnet_user_mismatched_direct_login_raises_before_connecting(self):
        from otto.host.unix_host import UnixHost

        host = UnixHost(
            ip="10.0.0.1",
            element=Element(name="router"),
            creds=[
                Cred(login="other", password="op"),
                Cred(login="admin", password="ap"),
            ],
            term="telnet",
            log=LogMode.QUIET,
        )

        with (
            patch("otto.host.connections.TelnetClient") as mock_cls,
            patch("otto.host.unix_host.run_telnet_login", new=AsyncMock()) as mock_login,
            pytest.raises(LoginProxyError, match=r"other.*admin"),
        ):
            await host.run_login(user="admin")

        # Failed before ever building a dedicated telnet client/connection.
        mock_cls.assert_not_called()
        mock_login.assert_not_awaited()
        await host.close()


# ---------------------------------------------------------------------------
# run_ssh_login — command= branch (container docker exec login)
# ---------------------------------------------------------------------------


def _fake_process() -> MagicMock:
    """Return a minimal fake SSHClientProcess sufficient to drive run_ssh_login."""
    proc = MagicMock()
    proc.stdin.write = MagicMock()
    proc.stdout.read = AsyncMock(return_value=b"")
    proc.change_terminal_size = MagicMock()
    proc.close = MagicMock()
    proc.returncode = None
    return proc


def _make_fake_asyncssh() -> MagicMock:
    """Return a MagicMock that satisfies asyncssh attribute lookups in run_ssh_login."""
    fake = MagicMock()
    # asyncssh.STDOUT is used in process_kwargs; any value is fine for the mock.
    fake.STDOUT = MagicMock()
    # asyncssh.misc.ConnectionLost is referenced in the read_remote closure;
    # must be an exception class so it can appear in an except clause.
    fake.misc.ConnectionLost = type("ConnectionLost", (Exception,), {})
    return fake


class TestRunSshLoginCommandBranch:
    """Cover the ``command=`` branch of ``run_ssh_login`` (lines ~433-435)."""

    @pytest.mark.asyncio
    async def test_run_ssh_login_passes_command_to_create_process(self):
        """When command= is given, create_process receives it as a kwarg."""
        proc = _fake_process()
        conn = MagicMock()
        conn.create_process = AsyncMock(return_value=proc)

        fake_asyncssh = _make_fake_asyncssh()

        with (
            patch.dict(sys.modules, {"asyncssh": fake_asyncssh}),
            patch.object(interact, "_run_bridge", new=AsyncMock()) as bridge,
            patch.object(interact, "_setup_raw_mode", return_value=None),
            patch.object(interact, "_restore_terminal"),
            patch.object(interact.sys, "stdin"),
            patch.object(interact.os, "write"),
        ):
            interact.sys.stdin.isatty = lambda: False
            interact.sys.stdin.fileno = lambda: 0
            await interact.run_ssh_login(
                conn=conn,
                host_name="h",
                command="docker exec -it abc /bin/sh",
            )

        conn.create_process.assert_awaited_once()
        kwargs = conn.create_process.await_args.kwargs
        assert kwargs.get("command") == "docker exec -it abc /bin/sh"
        bridge.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_run_ssh_login_no_command_omits_command_kwarg(self):
        """When command= is absent, create_process does NOT receive a command kwarg.

        This companion test proves the assertion above is branch-specific —
        the ``command`` key only enters ``process_kwargs`` on the taken branch.
        """
        proc = _fake_process()
        conn = MagicMock()
        conn.create_process = AsyncMock(return_value=proc)

        fake_asyncssh = _make_fake_asyncssh()

        with (
            patch.dict(sys.modules, {"asyncssh": fake_asyncssh}),
            patch.object(interact, "_run_bridge", new=AsyncMock()) as bridge,
            patch.object(interact, "_setup_raw_mode", return_value=None),
            patch.object(interact, "_restore_terminal"),
            patch.object(interact.sys, "stdin"),
            patch.object(interact.os, "write"),
        ):
            interact.sys.stdin.isatty = lambda: False
            interact.sys.stdin.fileno = lambda: 0
            await interact.run_ssh_login(conn=conn, host_name="h")

        conn.create_process.assert_awaited_once()
        kwargs = conn.create_process.await_args.kwargs
        assert "command" not in kwargs
        bridge.assert_awaited_once()


class TestRunSshLoginTerminalSize:
    """#785: the remote pty follows the real terminal, never an injected ``COLUMNS``.

    The CLI sets ``COLUMNS`` for its run when stdout is redirected, a
    launch-time snapshot; a login sized from it would freeze the remote pty
    at the launch width through every resize.
    """

    @pytest.mark.asyncio
    async def test_the_pty_and_every_resize_read_the_terminal(self, monkeypatch):
        from tests._fixtures.terminals import fake_terminals

        monkeypatch.setenv("COLUMNS", "200")
        fake_terminals(monkeypatch, {0: (100, 30)})
        proc = _fake_process()
        conn = MagicMock()
        conn.create_process = AsyncMock(return_value=proc)

        with (
            patch.dict(sys.modules, {"asyncssh": _make_fake_asyncssh()}),
            patch.object(interact, "_run_bridge", new=AsyncMock()) as bridge,
            patch.object(interact, "_setup_raw_mode", return_value=None),
            patch.object(interact, "_restore_terminal"),
            patch.object(interact.sys, "stdin"),
            patch.object(interact.os, "write"),
        ):
            interact.sys.stdin.isatty = lambda: False
            interact.sys.stdin.fileno = lambda: 0
            await interact.run_ssh_login(conn=conn, host_name="h")

        assert conn.create_process.await_args.kwargs["term_size"] == (100, 30)

        handlers: list = []
        loop = asyncio.get_running_loop()
        monkeypatch.setattr(loop, "add_signal_handler", lambda _sig, h: handlers.append(h))
        monkeypatch.setattr(loop, "remove_signal_handler", lambda _sig: True)
        remove = bridge.await_args.kwargs["install_sigwinch"]()
        fake_terminals(monkeypatch, {0: (120, 40)})
        [handler] = handlers
        handler()
        remove()
        proc.change_terminal_size.assert_called_with(120, 40)


# ---------------------------------------------------------------------------
# Task 9: _BridgeProxyIO — send() newline translation, expect() buffering
# ---------------------------------------------------------------------------


def _chunk_reader(chunks: list[bytes]):
    async def read() -> bytes:
        return chunks.pop(0)

    return read


async def _discard(_data: bytes) -> None:
    return None


class TestBridgeReadsKeepASplitCharacterWhole:
    """Remote chunks can split a multi-byte character; both bridge readers
    decode the stream, not each chunk, so ``é`` never becomes two U+FFFD."""

    @pytest.mark.asyncio
    async def test_proxy_io_expect(self):
        io = _BridgeProxyIO(_discard, _chunk_reader([b"\xc3", b"\xa9$ "]), newline=b"\n")

        assert await io.expect(r"\$ ", timeout=5) == "\N{LATIN SMALL LETTER E WITH ACUTE}$ "

    @pytest.mark.asyncio
    async def test_bridge_shell_session_read(self):
        session = interact._BridgeShellSession(
            _discard, _chunk_reader([b"\xc3", b"\xa9$ "]), newline=b"\n", command_frame=None
        )

        assert (
            await session.read_transport_until(pattern=re.compile(r"\$ "))
            == "\N{LATIN SMALL LETTER E WITH ACUTE}$ "
        )


class TestBridgeProxyIOSend:
    @pytest.mark.asyncio
    async def test_ssh_newline_keeps_lf(self):
        sent: list[bytes] = []

        async def write(data: bytes) -> None:
            sent.append(data)

        async def read() -> bytes:
            return b""

        io = _BridgeProxyIO(write, read, newline=b"\n")
        await io.send("su mysql\n")
        assert sent == [b"su mysql\n"]

    @pytest.mark.asyncio
    async def test_telnet_newline_translates_lf_to_cr(self):
        sent: list[bytes] = []

        async def write(data: bytes) -> None:
            sent.append(data)

        async def read() -> bytes:
            return b""

        io = _BridgeProxyIO(write, read, newline=b"\r")
        await io.send("su mysql\n")
        assert sent == [b"su mysql\r"]

    @pytest.mark.asyncio
    async def test_no_trailing_newline_is_unchanged(self):
        sent: list[bytes] = []

        async def write(data: bytes) -> None:
            sent.append(data)

        async def read() -> bytes:
            return b""

        io = _BridgeProxyIO(write, read, newline=b"\r")
        await io.send("no newline here")
        assert sent == [b"no newline here"]

    @pytest.mark.asyncio
    async def test_send_never_logs_regardless_of_log_arg(self):
        # `log` exists only to satisfy the ProxyIO protocol — this adapter has
        # no sink to leak a password to either way. Passing NEVER (as a
        # password hop does) must not raise or change behavior.
        sent: list[bytes] = []

        async def write(data: bytes) -> None:
            sent.append(data)

        async def read() -> bytes:
            return b""

        io = _BridgeProxyIO(write, read, newline=b"\n")
        await io.send("hunter2\n", log=LogMode.NEVER)
        assert sent == [b"hunter2\n"]


class TestBridgeProxyIOExpect:
    @pytest.mark.asyncio
    async def test_accumulates_across_reads_until_match(self):
        chunks = [b"foo", b"bar", b"Password:"]

        async def read() -> bytes:
            return chunks.pop(0)

        async def write(data: bytes) -> None:
            pass

        io = _BridgeProxyIO(write, read, newline=b"\n")
        out = await io.expect(r"[Pp]assword:")
        assert out == "foobarPassword:"

    @pytest.mark.asyncio
    async def test_str_pattern_is_compiled(self):
        async def read() -> bytes:
            return b"login: "

        async def write(data: bytes) -> None:
            pass

        io = _BridgeProxyIO(write, read, newline=b"\n")
        out = await io.expect("login:")
        assert out == "login:"

    @pytest.mark.asyncio
    async def test_times_out_when_pattern_never_arrives(self):
        async def read() -> bytes:
            # Blocks well past the short timeout below; asyncio.wait_for
            # cancels it rather than the test actually waiting this long.
            await asyncio.sleep(10)
            return b""  # pragma: no cover — unreachable, cancelled first

        async def write(data: bytes) -> None:
            pass

        io = _BridgeProxyIO(write, read, newline=b"\n")
        with pytest.raises(asyncio.TimeoutError):
            await io.expect(r"[Pp]assword:", timeout=0.05)

    @pytest.mark.asyncio
    async def test_raises_connection_error_on_remote_eof(self):
        async def read() -> bytes:
            return b""

        async def write(data: bytes) -> None:
            pass

        io = _BridgeProxyIO(write, read, newline=b"\n")
        with pytest.raises(ConnectionError):
            await io.expect(r"[Pp]assword:", timeout=1.0)

    @pytest.mark.asyncio
    async def test_consumes_matched_bytes_so_next_expect_reads_fresh(self):
        """A second expect() on the SAME instance for the same pattern must NOT
        re-match the first call's already-consumed bytes — it has to read fresh
        input. Otherwise a 2+-hop replay would fire hop 2's password blind
        against hop 1's leftover prompt. Proven by counting read_remote calls:
        the second expect must trigger at least one additional read."""
        read_calls = 0
        # Read 1 satisfies expect #1; read 2 (only reached if the buffer was
        # correctly trimmed) satisfies expect #2. A leftover-buffer bug would
        # let expect #2 return without ever reaching read 2.
        chunks = [b"first Password:", b"second Password:"]

        async def read() -> bytes:
            nonlocal read_calls
            read_calls += 1
            if not chunks:
                # If expect #2 (incorrectly) consumed nothing and looped for a
                # 3rd read, surface it as EOF rather than hanging.
                return b""
            return chunks.pop(0)

        async def write(data: bytes) -> None:
            pass

        io = _BridgeProxyIO(write, read, newline=b"\n")

        first = await io.expect(r"[Pp]assword:")
        assert first == "first Password:"
        assert read_calls == 1

        second = await io.expect(r"[Pp]assword:")
        # The second match came from the SECOND read, not the stale buffer.
        assert second == "second Password:"
        assert read_calls == 2


# ---------------------------------------------------------------------------
# Task 9: replaying the built-in `su` hop over _BridgeProxyIO via run_proxy
#
# ``run_proxy``/``run_undo`` now end every hop with a post-transition
# "echo <marker>"/expect(marker) resync (see
# ``otto.host.login_proxy._resync_shell``) — a real, bed-confirmed fix for a
# su/sudo/exit tty-flush race. ``_BridgeProxyIO.expect()`` does REAL regex
# matching against accumulated ``read_remote()`` chunks (unlike the simpler
# record-and-replay fakes elsewhere), so a fake `read_remote` that doesn't
# recognize the resync's echo probe and answer it would time out / hit EOF —
# breaking every test below. ``_is_resync_probe``/``_resync_reply`` make the
# fakes resync-aware; ``_drop_resync_probes`` keeps sent-sequence assertions
# meaningful by filtering the probe's own noise back out.
# ---------------------------------------------------------------------------


def _is_resync_probe(write: bytes) -> bool:
    """Whether *write* is the login-proxy engine's post-transition resync probe."""
    return (probe_marker(write.decode()) or "").endswith(RECOVER_SUFFIX)


def _resync_reply(sent: list[bytes]) -> bytes:
    """Build a read_remote() reply that satisfies expect() for the last probe.

    The probe prints ``<recover>$?__$(id -un)__``, its marker split across a
    variable (:func:`~otto.host.command_frame.whole_line_echo`); a real shell prints
    the expanded form ``<recover>0__<user>__``, which is what the resync
    pattern matches — echoing the probe text back verbatim (with its literal
    ``$?`` and ``$(id -un)``) does not. The USER half matters as much as the
    digit: the resync proves who answered, not merely that someone did, and
    checks it against the login the hop set out to become.

    So the identity is DERIVED by replaying the writes so far, not pinned to a
    constant. A pinned one answers every hop with the same name — which passes
    only while nothing reads it, and goes stale the moment a test grows a hop.
    """
    marker = probe_marker(sent[-1].decode())
    assert marker is not None, sent[-1]
    user = replay(sent).user.encode()
    return b"\n" + marker.encode() + b"0__" + user + b"__\n"


def _drop_resync_probes(writes: list[bytes]) -> list[bytes]:
    """Filter the resync's own echo probes out of a `sent`/write log."""
    return [w for w in writes if not _is_resync_probe(w)]


class TestReplaySuHopOverBridge:
    @pytest.mark.asyncio
    async def test_sends_su_command_then_password_on_prompt(self):
        sent: list[bytes] = []
        chunks = [b"Password:"]

        async def write_remote(data: bytes) -> None:

            data = reveal_bytes(data)  # what the transport writes
            sent.append(data)

        async def read_remote() -> bytes:
            if sent and _is_resync_probe(sent[-1]):
                return _resync_reply(sent)
            return chunks.pop(0) if chunks else b""

        io = _BridgeProxyIO(write_remote, read_remote, newline=b"\n")
        hop = Cred(login="mysql", password="sqlpw", proxy="su", via="admin")
        await run_proxy(io, hop, via=Cred(login="admin"), host_id="h1")

        assert _drop_resync_probes(sent) == [b"su - mysql\n", b"sqlpw\n"]

    @pytest.mark.asyncio
    async def test_timeout_surfaces_as_login_proxy_error_with_context(self):
        """A hop whose prompt never arrives times out inside `expect`; `run_proxy`
        wraps that into a `LoginProxyError` naming the host, login, and proxy."""

        async def slow_proxy(io: object, ctx: object) -> None:
            await io.expect("this-never-arrives", timeout=0.05)  # type: ignore[attr-defined]

        register_login_proxy("slow-test-proxy", slow_proxy)
        try:

            async def write_remote(data: bytes) -> None:
                pass

            async def read_remote() -> bytes:
                await asyncio.sleep(10)
                return b""  # pragma: no cover — unreachable, cancelled first

            io = _BridgeProxyIO(write_remote, read_remote, newline=b"\n")
            hop = Cred(login="mysql", proxy="slow-test-proxy")
            with pytest.raises(LoginProxyError, match=r"h1.*mysql.*slow-test-proxy"):
                await run_proxy(io, hop, via=Cred(login="admin"), host_id="h1")
        finally:
            LOGIN_PROXIES.unregister(name="slow-test-proxy")


# ---------------------------------------------------------------------------
# Task 9: _replay_proxy_hops — via-chain sourcing across multiple hops
# ---------------------------------------------------------------------------


class TestReplayProxyHops:
    @pytest.mark.asyncio
    async def test_noop_when_no_hops(self):
        sent: list[bytes] = []

        async def write_remote(data: bytes) -> None:

            data = reveal_bytes(data)  # what the transport writes
            sent.append(data)

        async def read_remote() -> bytes:
            return b""

        await _replay_proxy_hops(
            write_remote=write_remote,
            read_remote=read_remote,
            newline=b"\n",
            proxy_hops=[],
            via_login="root",
            host_id="h1",
        )
        assert sent == []

    @pytest.mark.asyncio
    async def test_multi_hop_sends_each_hop_in_order(self):
        sent: list[bytes] = []
        replies = [b"Password:", b"Password:"]

        async def write_remote(data: bytes) -> None:

            data = reveal_bytes(data)  # what the transport writes
            sent.append(data)

        async def read_remote() -> bytes:
            if sent and _is_resync_probe(sent[-1]):
                return _resync_reply(sent)
            return replies.pop(0) if replies else b""

        hops = [
            Cred(login="mysql", password="pw1", proxy="su", via="admin"),
            Cred(login="app", password="pw2", proxy="su", via="mysql"),
        ]
        await _replay_proxy_hops(
            write_remote=write_remote,
            read_remote=read_remote,
            newline=b"\n",
            proxy_hops=hops,
            via_login="admin",
            host_id="h1",
        )
        assert _drop_resync_probes(sent) == [b"su - mysql\n", b"pw1\n", b"su - app\n", b"pw2\n"]

    @pytest.mark.asyncio
    async def test_each_hop_waits_for_its_own_fresh_prompt(self):
        """Regression: the shared _BridgeProxyIO must consume matched bytes so
        hop 2 waits for a NEWLY read prompt instead of re-matching hop 1's
        leftover "Password:". Proven by counting read_remote calls — a 2-hop
        chain must read the prompt twice (once per hop) for its password, plus
        once more per hop for the engine's post-transition resync (Task: resync
        fix), plus one for the landing shell's proof before the first hop
        (#2080) — 5 reads total. A leftover buffer would let a later expect()
        re-match stale bytes instead of reading fresh, undershooting this
        count."""
        read_calls = 0
        sent: list[bytes] = []
        # One prompt per hop; each only becomes visible on its own read.
        prompts = [b"Password:", b"Password:"]

        async def write_remote(data: bytes) -> None:

            data = reveal_bytes(data)  # what the transport writes
            sent.append(data)

        async def read_remote() -> bytes:
            nonlocal read_calls
            read_calls += 1
            if sent and _is_resync_probe(sent[-1]):
                return _resync_reply(sent)
            return prompts.pop(0) if prompts else b""

        hops = [
            Cred(login="mysql", password="pw1", proxy="su", via="admin"),
            Cred(login="app", password="pw2", proxy="su", via="mysql"),
        ]
        await _replay_proxy_hops(
            write_remote=write_remote,
            read_remote=read_remote,
            newline=b"\n",
            proxy_hops=hops,
            via_login="admin",
            host_id="h1",
        )
        # 1 landing proof + 2 hops x (1 password prompt + 1 resync marker) = 5
        # reads. A leftover buffer would let a later expect() re-match stale
        # bytes, undershooting.
        assert read_calls == 5

    @pytest.mark.asyncio
    async def test_via_is_sourced_from_the_previous_hops_login(self):
        """Mirrors SessionManager._apply_login_proxy: hop N's `via` is hop
        N-1's login, not the original transport login repeated for every hop."""
        seen_vias: list[str] = []
        sent: list[bytes] = []

        async def track_via(io: object, ctx: object) -> None:
            seen_vias.append(ctx.via.login)  # type: ignore[attr-defined]
            # Send the switch too. A proxy that records and sends nothing
            # describes a hop that never happened, and the resync's identity
            # check reads it as exactly that.
            await io.send(f"su - {ctx.target.login}\n")  # type: ignore[attr-defined]

        register_login_proxy("track-via-test", track_via)
        try:

            async def write_remote(data: bytes) -> None:

                data = reveal_bytes(data)  # what the transport writes
                sent.append(data)

            async def read_remote() -> bytes:
                if sent and _is_resync_probe(sent[-1]):
                    return _resync_reply(sent)
                # This shell is QUIET: it neither answers nor closes. b"" is
                # EOF to the bridge and endless noise spins the read loop, so
                # the honest model is a read that simply never returns --
                # `_BridgeProxyIO.expect` wraps this in `asyncio.wait_for`,
                # which cancels it and raises TimeoutError on schedule. The
                # engine now spends its settle watching for a credential
                # prompt, so every hop performs one such read.
                await asyncio.Event().wait()
                raise AssertionError("unreachable")

            hops = [
                Cred(login="mysql", proxy="track-via-test"),
                Cred(login="app", proxy="track-via-test"),
            ]
            await _replay_proxy_hops(
                write_remote=write_remote,
                read_remote=read_remote,
                newline=b"\n",
                proxy_hops=hops,
                via_login="admin",
                host_id="h1",
            )
        finally:
            LOGIN_PROXIES.unregister(name="track-via-test")
        assert seen_vias == ["admin", "mysql"]


# ---------------------------------------------------------------------------
# The engine resync (_resync_shell) must be sound in BOTH pty echo modes.
# _BridgeProxyIO does a REAL unanchored regex.search, so these two tests
# exercise the actual matching _resync_shell relies on — now the echo-proof
# `$?`-digit probe (BashFrame.recover/recover_pattern), not a lookbehind:
#
# - echo-ON (the interact bridge leaves the pty echoing): the resync's own
#   probe, `echo "<recover>$?__"`, is echoed back on the read stream verbatim
#   — literal `$?`, not digits. `recover_pattern` (`<recover>(\d+)__`) cannot
#   match a literal `$?`, so the echoed probe is harmlessly skipped and the
#   resync keeps reading until a REAL shell evaluates `$?` and prints the
#   digit form `<recover>0__`.
# - echo-OFF (framed switch_user/as_user/establishment run `stty -echo`, which
#   persists across su/sudo): the probe is NOT echoed, so the shell's digit
#   output glues onto the prior prompt with no leading newline. The pattern
#   is unanchored (no `^`/`\r`/`\n` requirement), so it still matches a
#   marker glued mid-line — verified on the live bed to matter for the framed
#   path, which would otherwise hang waiting for a line start that never
#   comes.
#
# The lookbehind this module's comments used to describe is gone; the
# echo-proof `$?` digit form is what provides soundness now.
# ---------------------------------------------------------------------------


class TestResyncSoundInBothEchoModes:
    @pytest.mark.asyncio
    async def test_echo_on_ignores_its_own_echoed_probe_and_waits_for_real_line(self):
        """Echo-ON bridge: the resync must skip the marker inside its OWN echoed
        `echo "<recover>$?__"` probe (a literal, un-evaluated `$?`, not digits)
        and only accept the shell's real digit-form output. Proven by feeding
        the echoed probe back FIRST, then the real digit line, and asserting
        the resync had to read PAST its own echo (2 reads). With a pattern
        that could match the literal `$?` text this would match on read 1 and
        stop — reads==1."""
        sent: list[bytes] = []
        reads = 0

        async def write_remote(data: bytes) -> None:

            data = reveal_bytes(data)  # what the transport writes
            sent.append(data)

        async def read_remote() -> bytes:
            nonlocal reads
            reads += 1
            probe = sent[-1].decode("utf-8")
            marker = probe_marker(probe)
            if reads == 1:
                # Only the echoed probe comes back — literal "$?", not
                # digits. recover_pattern (`<recover>(\d+)__`) must reject it.
                return probe.encode()
            # The shell's real output: `$?` and `$(id -un)` both evaluated.
            return f"{marker}0__mysql__\n".encode()

        io = _BridgeProxyIO(write_remote, read_remote, newline=b"\n")
        await _resync_shell(io, host_id="h1", hop_login="mysql")

        # Had to read past its own echo (read 1) to the real output (read 2).
        assert reads == 2

    @pytest.mark.asyncio
    async def test_echo_off_matches_marker_glued_to_prompt(self):
        """Echo-OFF framed path: with `stty -echo` the probe is NOT echoed, so
        the shell's digit-form output glues directly after the prior prompt
        with no leading newline (e.g. `test@host:~$ <recover>0__`). The resync
        must still match it — `recover_pattern` is unanchored (no
        `^`/`\\r`/`\\n` requirement), so a marker glued mid-line still matches
        despite not following `echo ` at all here. A pure line-start anchor
        would reject this and the framed switch_user/as_user path would hang,
        which is exactly what was observed on the live bed."""
        sent: list[bytes] = []

        async def write_remote(data: bytes) -> None:

            data = reveal_bytes(data)  # what the transport writes
            sent.append(data)

        async def read_remote() -> bytes:
            marker = probe_marker(sent[-1].decode("utf-8"))
            # Echo-off: no echoed probe; the shell's digit-form output glues
            # onto a fake prompt.
            return f"test@test1:/home/vagrant$ {marker}0__mysql__\r\n".encode()

        io = _BridgeProxyIO(write_remote, read_remote, newline=b"\n")
        # Must NOT raise (a line-anchor would time out all attempts and raise).
        await _resync_shell(io, host_id="h1", hop_login="mysql")


# ---------------------------------------------------------------------------
# Task 9: run_ssh_login / run_telnet_login wire proxy_hops through before
# the bridge pumps start
# ---------------------------------------------------------------------------


class TestRunLoginProxyHopWiring:
    @pytest.mark.asyncio
    async def test_run_ssh_login_replays_hops_before_bridge_with_lf_newline(self):
        proc = _fake_process()
        conn = MagicMock()
        conn.create_process = AsyncMock(return_value=proc)
        fake_asyncssh = _make_fake_asyncssh()
        hop = Cred(login="mysql", proxy="su")

        calls: list[tuple] = []

        async def fake_replay(**kwargs: object) -> None:
            calls.append(
                (
                    "replay",
                    kwargs["newline"],
                    kwargs["proxy_hops"],
                    kwargs["via_login"],
                    kwargs["host_id"],
                )
            )

        async def fake_bridge(**kwargs: object) -> None:
            calls.append(("bridge",))

        with (
            patch.dict(sys.modules, {"asyncssh": fake_asyncssh}),
            patch.object(interact, "_replay_proxy_hops", new=AsyncMock(side_effect=fake_replay)),
            patch.object(interact, "_run_bridge", new=AsyncMock(side_effect=fake_bridge)),
            patch.object(interact, "_setup_raw_mode", return_value=None),
            patch.object(interact, "_restore_terminal"),
            patch.object(interact.sys, "stdin"),
            patch.object(interact.os, "write"),
        ):
            interact.sys.stdin.isatty = lambda: False
            interact.sys.stdin.fileno = lambda: 0
            await interact.run_ssh_login(
                conn=conn,
                host_name="h",
                proxy_hops=[hop],
                via_login="admin",
                host_id="h1",
            )

        assert calls == [("replay", b"\n", [hop], "admin", "h1"), ("bridge",)]

    @pytest.mark.asyncio
    async def test_run_ssh_login_no_hops_still_calls_replay_as_noop(self):
        """No proxy_hops: _replay_proxy_hops is still called (it no-ops on empty)."""
        proc = _fake_process()
        conn = MagicMock()
        conn.create_process = AsyncMock(return_value=proc)
        fake_asyncssh = _make_fake_asyncssh()

        with (
            patch.dict(sys.modules, {"asyncssh": fake_asyncssh}),
            patch.object(interact, "_run_bridge", new=AsyncMock()) as bridge,
            patch.object(interact, "_setup_raw_mode", return_value=None),
            patch.object(interact, "_restore_terminal"),
            patch.object(interact.sys, "stdin"),
            patch.object(interact.os, "write"),
        ):
            interact.sys.stdin.isatty = lambda: False
            interact.sys.stdin.fileno = lambda: 0
            await interact.run_ssh_login(conn=conn, host_name="h")

        bridge.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_run_telnet_login_replays_hops_before_bridge_with_cr_newline(self):
        reader = AsyncMock()
        writer = MagicMock()
        client = MagicMock()
        client.reader = reader
        client.writer = writer
        hop = Cred(login="mysql", proxy="su")

        calls: list[tuple] = []

        async def fake_replay(**kwargs: object) -> None:
            calls.append(
                (
                    "replay",
                    kwargs["newline"],
                    kwargs["proxy_hops"],
                    kwargs["via_login"],
                    kwargs["host_id"],
                )
            )

        async def fake_bridge(**kwargs: object) -> None:
            calls.append(("bridge",))

        with (
            patch.object(interact, "_replay_proxy_hops", new=AsyncMock(side_effect=fake_replay)),
            patch.object(interact, "_run_bridge", new=AsyncMock(side_effect=fake_bridge)),
            patch.object(interact, "_setup_raw_mode", return_value=None),
            patch.object(interact, "_restore_terminal"),
            patch.object(interact.sys, "stdin"),
            patch.object(interact.os, "write"),
        ):
            interact.sys.stdin.isatty = lambda: False
            interact.sys.stdin.fileno = lambda: 0
            await interact.run_telnet_login(
                client=client,
                host_name="h",
                proxy_hops=[hop],
                via_login="admin",
                host_id="h1",
            )

        assert calls == [("replay", b"\r", [hop], "admin", "h1"), ("bridge",)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("label", "kwargs"), [("telnet", {}), ("console", {"transport_label": "console"})]
)
async def test_run_telnet_login_banner_names_the_transport(label, kwargs):
    """The banner names the transport the human is on: ``telnet`` by default,
    ``console`` for a serial console bridged by ``otto host <id> login``."""
    client = MagicMock()
    client.reader = AsyncMock()
    client.writer = MagicMock()
    captured: dict = {}

    async def fake_bridge(**kw: object) -> None:
        captured.update(kw)

    with (
        patch.object(interact, "_run_bridge", new=AsyncMock(side_effect=fake_bridge)),
        patch.object(interact, "_setup_raw_mode", return_value=None),
        patch.object(interact, "_restore_terminal"),
        patch.object(interact.sys, "stdin"),
    ):
        interact.sys.stdin.isatty = lambda: False
        interact.sys.stdin.fileno = lambda: 0
        await interact.run_telnet_login(client=client, host_name="h", **kwargs)

    assert captured["banner"] == (
        f"[otto] interactive session with h ({label}). Press Ctrl+] to disconnect."
    )


@pytest.mark.asyncio
async def test_run_telnet_login_reports_a_notice_before_the_bridge(capsys):
    """``login --force``'s reset outcome reaches the human as an ``[otto]``
    status line, before the pumps start."""
    client = MagicMock()
    client.reader = AsyncMock()
    client.writer = MagicMock()
    seen_at_bridge: list[str] = []

    async def fake_bridge(**kw: object) -> None:
        seen_at_bridge.append(capsys.readouterr().err)

    with (
        patch.object(interact, "_run_bridge", new=AsyncMock(side_effect=fake_bridge)),
        patch.object(interact, "_setup_raw_mode", return_value=None),
        patch.object(interact, "_restore_terminal"),
        patch.object(interact.sys, "stdin"),
    ):
        interact.sys.stdin.isatty = lambda: False
        interact.sys.stdin.fileno = lambda: 0
        await interact.run_telnet_login(
            client=client,
            host_name="h",
            transport_label="console",
            notice="h: console s:1 reset: login prompt restored",
        )

    assert "[otto] h: console s:1 reset: login prompt restored" in seen_at_bridge[0]


@pytest.mark.asyncio
async def test_run_telnet_login_writes_the_notice_to_the_session_log(tmp_path):
    """The ``login --force`` reset outcome is recorded in ``session.log`` too,
    not only printed: the log is the record of what the session found."""
    client = MagicMock()
    client.reader = AsyncMock()
    client.writer = MagicMock()
    log_path = tmp_path / "session.log"

    with (
        patch.object(interact, "_session_log_path", return_value=log_path),
        patch.object(interact, "_run_bridge", new=AsyncMock()),
        patch.object(interact, "_setup_raw_mode", return_value=None),
        patch.object(interact, "_restore_terminal"),
        patch.object(interact.sys, "stdin"),
    ):
        interact.sys.stdin.isatty = lambda: False
        interact.sys.stdin.fileno = lambda: 0
        await interact.run_telnet_login(
            client=client,
            host_name="h",
            transport_label="console",
            notice="h: console s:1 reset: login prompt restored",
        )

    lines = log_path.read_text(encoding="utf-8").splitlines()
    assert any(
        line.endswith("@h > | [otto] h: console s:1 reset: login prompt restored") for line in lines
    ), lines
