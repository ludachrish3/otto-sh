"""A probe answered late leaves nothing on the line for the next reader.

The session handshake and the post-timeout recovery resend their probe on an
interval until the shell answers, with the session's markers on every
resend. A shell that is slow, not deaf, answers every probe it was sent, and
the first answer confirms it; the later answers must not be left on the line,
where a login proxy's ``expect`` would read them and log otto's markers and
calibration lines as the session's output.
"""

import asyncio
import logging
import re

import pytest

from otto.host.session import ShellSession, _SessionProxyIO
from otto.logger.mode import LogMode
from tests._fixtures.clock import LONG_DEADLINE, stepped_loop_clock
from tests._fixtures.dialect_shell import CHANGED_SETTINGS
from tests._fixtures.fake_shell import probe_marker
from tests.conformance._vocabulary import OTTO_SENTINEL_PREFIX
from tests.unit.host._pty_session import PtySession
from tests.unit.host._session_feed import onlcr_handshake_reply
from tests.unit.host.test_session import MockSession
from tests.unit.host.test_terminal_restore import FOUND_SETTINGS, _Line, _session_on

_CALIBRATION_LINES = {
    line
    for raw in onlcr_handshake_reply("READY").split("\r\n")
    for line in (raw, raw.rstrip("\r"))
    if line and line != "READY"
}
"""The calibration lines as an ``onlcr`` terminal delivers them, and as a relay records them."""


def _logging_reader(session) -> tuple[_SessionProxyIO, list[tuple[str, str, LogMode]]]:
    """The reader a login proxy's ``su`` step uses: everything it reads is logged as output."""
    logged: list[tuple[str, str, LogMode]] = []
    io = _SessionProxyIO(
        session,
        lambda text, mode: logged.append(("command", text, mode)),
        lambda text, mode: logged.append(("output", text, mode)),
        fold_log=lambda mode: mode,
    )
    return io, logged


def _leaked(logged: list[tuple[str, str, LogMode]]) -> list[str]:
    return [
        text
        for sink, text, _mode in logged
        if sink == "output" and (OTTO_SENTINEL_PREFIX in text or text in _CALIBRATION_LINES)
    ]


class _SlowFirstAnswer(PtySession):
    """Bash on a pty, whose answers the session reads only once a second probe is written.

    That is what a shell slower than the resend interval looks like from
    otto's side, in the same order on any machine. It records what the
    handshake read, so the test can show the shell did answer twice.
    """

    def __init__(self) -> None:
        super().__init__("bash")
        self.writes = 0
        self.handshake_reads: list[str] = []
        self.in_handshake = True
        self._resent = asyncio.Event()

    async def write_transport(self, *, data) -> None:
        await super().write_transport(data=data)
        self.writes += 1
        if self.writes >= 2:
            self._resent.set()

    async def read_transport_until(self, *, pattern: re.Pattern[str]) -> str:
        await self._resent.wait()
        got = await super().read_transport_until(pattern=pattern)
        if self.in_handshake:
            self.handshake_reads.append(got)
        return got


@pytest.mark.asyncio
async def test_a_late_handshake_answer_is_not_logged_by_the_next_reader(caplog) -> None:
    session = _SlowFirstAnswer()
    io, logged = _logging_reader(session)
    try:
        await session.open_transport()
        session._init_probe_interval = 0.2
        with caplog.at_level(logging.DEBUG, logger="otto"):
            await session._handshake(opening=True)
            session.in_handshake = False
            # What a login proxy's su step does next: type its line, read to su's prompt.
            await io.send("echo Pass''word:\n")
            await io.expect(re.compile(r"Password:"), timeout=5)
    finally:
        await session.close()

    outputs = [text for sink, text, _mode in logged if sink == "output"]
    assert "Password:" in outputs[-1]
    assert _leaked(logged) == []
    loud = [
        r.getMessage()
        for r in caplog.records
        if r.levelno >= logging.INFO and OTTO_SENTINEL_PREFIX in r.getMessage()
    ]
    assert loud == []
    # The control: the shell answered the session's READY more than once, and
    # the handshake read every answer off the line.
    ready = session.markers.ready
    assert "".join(session.handshake_reads).count(ready) >= 2
    # And the measurement came from one answer, as the terminal gave it.
    assert session.terminal_mapping == "onlcr"
    assert session.echoes is False


class _FlushedFirstProbe(_Line):
    """A console line whose login flushed the first handshake typed: it is never answered."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.flushed = False

    def write(self, data: bytes) -> None:
        if not self.flushed:
            self.flushed = True
            self.events.append(data.decode())
            return
        super().write(data)


@pytest.mark.asyncio
async def test_a_flushed_first_probe_keeps_the_measurement_and_the_settings_found() -> None:
    """The ordinary telnet login: probe 1 lost, probe 2 answered, then the closing probe.

    The closing probe's answer carries a READY and a saved record of its own
    id, so the measurement and the settings must come from probe 2's answer.
    """
    session, events = _session_on(
        console=True, record=FOUND_SETTINGS, later_record=CHANGED_SETTINGS
    )
    # The same line, but its login flushed the first probe.
    session._writer = _FlushedFirstProbe(
        session._reader, events, FOUND_SETTINGS, later_record=CHANGED_SETTINGS
    )
    with stepped_loop_clock() as clock:
        opening = asyncio.ensure_future(session._ensure_initialized())

        async def first_write() -> None:
            while not events:  # noqa: ASYNC110 — the fake sets no event to wait on
                await asyncio.sleep(0)

        await asyncio.wait_for(first_write(), 5)
        clock.advance(1.0)  # past the resend interval, far short of the deadline
        await asyncio.wait_for(opening, 5)
    handshakes = [e for e in events if probe_marker(e.lstrip(" ").replace("\n", "\r"))]
    assert len(handshakes) >= 3  # the flushed probe, the answered one, the closing one
    assert session.terminal_mapping == "identity"
    assert session._saved_terminal == FOUND_SETTINGS


@pytest.mark.asyncio
async def test_a_late_recovery_answer_is_not_logged_by_the_next_reader() -> None:
    """Recovery through its real adapter: two RECOVER answers, then a logging reader."""
    s = MockSession()
    await s.open_transport()
    s._initialized = True
    s._alive = True
    io, logged = _logging_reader(s)
    with stepped_loop_clock() as clock:
        recovering = asyncio.ensure_future(s._confirm_recovered(LONG_DEADLINE))

        async def written(count: int) -> None:
            while len(s.written) < count and not recovering.done():  # noqa: ASYNC110 — the mock sets no event to wait on
                await asyncio.sleep(0)

        await asyncio.wait_for(written(1), 5)
        clock.advance(1.0)  # the first probe's wait runs out; it is sent again
        await asyncio.wait_for(written(2), 5)
        # The shell was slow, not deaf: it answers both probes, in order.
        answer = f"\r\n{s.markers.recover}0__\r\nprompt$ "
        s.feed(answer + answer)
        await asyncio.wait_for(written(3), 5)
        closing = probe_marker(s.written[-1])
        assert closing is not None
        assert closing != s.markers.recover
        s.feed(f"\r\n{closing}0__\r\nprompt$ ")
        await asyncio.wait_for(recovering, 5)
        assert s._alive
        s.feed("Password:")
        await io.expect(re.compile(r"Password:"), timeout=5)
    assert _leaked(logged) == []


def _marker_records(caplog) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.levelno > logging.DEBUG and OTTO_SENTINEL_PREFIX in r.getMessage()
    ]


@pytest.mark.asyncio
async def test_a_handshake_whose_line_is_not_cleared_fails_the_open(caplog) -> None:
    """Two READY answers, the closing probe unanswered: the open fails; no reader is admitted."""
    s = MockSession()
    s._init_probe_interval = ShellSession._init_probe_interval  # this test is about the resend
    await s.open_transport()
    with caplog.at_level(logging.DEBUG, logger="otto"), stepped_loop_clock() as clock:
        opening = asyncio.ensure_future(s._ensure_initialized())

        async def written(count: int) -> None:
            while len(s.written) < count and not opening.done():  # noqa: ASYNC110 — the mock sets no event to wait on
                await asyncio.sleep(0)

        await asyncio.wait_for(written(1), 5)
        clock.advance(1.0)  # the first probe's wait runs out; it is sent again
        await asyncio.wait_for(written(2), 5)
        # Slow, not deaf: both probes are answered; the second answer waits unread.
        reply = onlcr_handshake_reply(s.markers.ready)
        s.feed(reply + reply)
        await asyncio.wait_for(written(3), 5)
        assert probe_marker(s.written[-1]) != s.markers.ready  # the closing probe
        clock.advance()  # its answer never comes: the deadline runs out under the read
        with pytest.raises(ConnectionError, match="could not be cleared from the line"):
            await asyncio.wait_for(opening, 5)
    assert not s._alive
    assert not s._initialized
    with pytest.raises(RuntimeError, match="session is closed"):
        await s.expect(re.compile(r"prompt"), timeout=5)
    assert _marker_records(caplog) == []


@pytest.mark.asyncio
async def test_a_recovery_whose_line_is_not_cleared_retires_the_session(caplog) -> None:
    """Two RECOVER answers, the closing probe unanswered: not recovered, and no reader admitted."""
    s = MockSession()
    await s.open_transport()
    s._initialized = True
    s._alive = True
    with caplog.at_level(logging.DEBUG, logger="otto"), stepped_loop_clock() as clock:
        recovering = asyncio.ensure_future(s._confirm_recovered(LONG_DEADLINE))

        async def written(count: int) -> None:
            while len(s.written) < count and not recovering.done():  # noqa: ASYNC110 — the mock sets no event to wait on
                await asyncio.sleep(0)

        await asyncio.wait_for(written(1), 5)
        clock.advance(1.0)
        await asyncio.wait_for(written(2), 5)
        answer = f"\r\n{s.markers.recover}0__\r\nprompt$ "
        s.feed(answer + answer)
        await asyncio.wait_for(written(3), 5)
        clock.advance()  # the closing answer never comes
        await asyncio.wait_for(recovering, 5)
    assert not s._alive
    with pytest.raises(RuntimeError, match="not alive"):
        await s.expect(re.compile(r"prompt"), timeout=5)
    assert _marker_records(caplog) == []
