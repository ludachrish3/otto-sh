"""Unit tests for the shared shell-liveness confirmation loop."""

import asyncio
import logging
import re

import pytest

from otto.host import shell_liveness
from otto.host.command_frame import SessionMarkers
from otto.host.output_codec import PatternReader
from otto.host.shell_liveness import Liveness, confirm_live
from tests._fixtures.clock import LONG_DEADLINE, stepped_loop_clock

_FIXED = SessionMarkers.for_session(session_id="cafef00d")
OTTO = "__OTTO_"


def _render(m: SessionMarkers) -> str:
    return f"probe {m.end_prefix}\n"


def _pattern(m: SessionMarkers) -> re.Pattern[str]:
    return re.compile(re.escape(m.end_prefix) + r"(\d+)__")


class _FakeIO:
    """send/expect fake: expect times out `fail_times` times, then matches."""

    def __init__(self, fail_times: int, sleep_on_fail: bool = False) -> None:
        self.sent: list[str] = []
        self._fail_times = fail_times
        self.calls = 0
        self._sleep_on_fail = sleep_on_fail

    async def send(self, text: str) -> None:
        self.sent.append(text)

    async def expect(self, pattern: re.Pattern[str], timeout: float) -> str:
        self.calls += 1
        if self.calls <= self._fail_times:
            if self._sleep_on_fail:
                await asyncio.sleep(timeout)
            raise asyncio.TimeoutError
        return "matched"


def _fixed_markers() -> SessionMarkers:
    return _FIXED


@pytest.mark.asyncio
async def test_confirms_on_first_probe():
    io = _FakeIO(fail_times=0)
    ok = await confirm_live(
        io.send,
        io.expect,
        _render,
        _pattern,
        _fixed_markers,
        settle=0.0,
        probe_timeout=0.5,
        deadline=5.0,
    )
    assert ok is Liveness.CLEAN
    assert len(io.sent) == 1
    assert io.calls == 1  # one read: the sunny day reads nothing more


@pytest.mark.asyncio
async def test_resends_past_timeouts_then_confirms():
    io = _FakeIO(fail_times=2)
    ok = await confirm_live(
        io.send,
        io.expect,
        _render,
        _pattern,
        _fixed_markers,
        settle=0.0,
        probe_timeout=0.5,
        deadline=5.0,
    )
    assert ok is Liveness.CLEAN
    # Two resends, the one that landed, and the closing probe that takes the
    # later answers off the line, with markers none of the others carried.
    assert io.sent[:3] == [_render(_FIXED)] * 3
    assert len(io.sent) == 4
    assert _FIXED.end_prefix not in io.sent[3]


@pytest.mark.asyncio
async def test_returns_false_when_deadline_elapses():
    io = _FakeIO(fail_times=999, sleep_on_fail=True)
    with stepped_loop_clock() as clock:
        probing = asyncio.ensure_future(
            confirm_live(
                io.send,
                io.expect,
                _render,
                _pattern,
                _fixed_markers,
                settle=0.0,
                probe_timeout=LONG_DEADLINE,
                deadline=LONG_DEADLINE,
            )
        )

        async def first_probe() -> None:
            while io.calls < 1:  # noqa: ASYNC110 — the fake sets no event to wait on
                await asyncio.sleep(0)

        try:
            await asyncio.wait_for(first_probe(), 5)
        finally:
            clock.advance()  # the first probe is waiting: the deadline runs out under it
        ok = await asyncio.wait_for(probing, 5)
    assert ok is Liveness.DEAD
    assert io.calls == 1


@pytest.mark.asyncio
async def test_settles_before_first_probe(monkeypatch):
    io = _FakeIO(fail_times=0)
    events: list[str] = []

    async def _record_sleep(duration: float) -> None:
        events.append(f"sleep:{duration}")

    monkeypatch.setattr(shell_liveness.asyncio, "sleep", _record_sleep)
    orig_send = io.send

    async def _tracked_send(text: str) -> None:
        events.append("send")
        await orig_send(text)

    await confirm_live(
        _tracked_send,
        io.expect,
        _render,
        _pattern,
        _fixed_markers,
        settle=0.3,
        probe_timeout=0.5,
        deadline=5.0,
    )
    assert events[0] == "sleep:0.3"  # settle happens BEFORE the first send
    assert "send" in events


@pytest.mark.asyncio
async def test_fresh_markers_used_per_probe():
    io = _FakeIO(fail_times=1)  # one timeout, then match -> two probes
    seen: list[str] = []

    def _counting_markers() -> SessionMarkers:
        return SessionMarkers.for_session(session_id=f"id{len(seen)}")

    def _render_track(m: SessionMarkers) -> str:
        seen.append(m.end_prefix)
        return f"probe {m.end_prefix}\n"

    await confirm_live(
        io.send,
        io.expect,
        _render_track,
        _pattern,
        _counting_markers,
        settle=0.0,
        probe_timeout=0.5,
        deadline=5.0,
    )
    # Distinct per probe, and so no closing probe: the read that matched the
    # last probe had read past every earlier answer.
    assert seen == ["__OTTO_id0_END__", "__OTTO_id1_END__"]


class _Line:
    """A shell on an ordered line, read through otto's own :class:`PatternReader`.

    Each probe is answered with its marker once *answer_from* probes have
    been sent: a shell slower than the resend interval answers every probe
    it was sent then, in order. A probe whose number is in *unanswered* is
    never answered. A read for a probe not yet answered times out at once,
    as the resend interval running out would; any other read waits on the
    loop's clock for the bytes to arrive.
    """

    def __init__(self, *, answer_from: int = 1, unanswered: frozenset[int] = frozenset()) -> None:
        self._chunks: asyncio.Queue[bytes] = asyncio.Queue()
        self.reader = PatternReader(self._chunks.get)
        self._answer_from = answer_from
        self._unanswered = unanswered
        self._held: list[str] = []
        self._answered: set[str] = set()
        self.sent: list[str] = []
        self.timeouts: list[float] = []

    async def send(self, text: str) -> None:
        self.sent.append(text)
        if len(self.sent) in self._unanswered:
            return
        self._held.append(text.split()[1])
        if len(self.sent) >= self._answer_from:
            for prefix in self._held:
                self._answered.add(prefix)
                self._chunks.put_nowait(f"prompt$ {prefix}0__\r\n".encode())
            self._held.clear()

    async def expect(self, pattern: re.Pattern[str], timeout: float) -> str:
        self.timeouts.append(timeout)
        if not any(pattern.search(f"{prefix}0__") for prefix in self._answered) and not any(
            pattern.search(f"{prefix}0__") for prefix in self._unanswered_prefixes()
        ):
            raise asyncio.TimeoutError
        found = await asyncio.wait_for(self.reader.read_until(pattern), timeout)
        assert found is not None
        return found

    def _unanswered_prefixes(self) -> list[str]:
        return [self.sent[n - 1].split()[1] for n in self._unanswered if n <= len(self.sent)]

    def left(self) -> str:
        """What is still on the line: unmatched text and what has arrived unread."""
        queued = b""
        while not self._chunks.empty():
            queued += self._chunks.get_nowait()
        return self.reader.take_unmatched() + queued.decode()


async def _confirm(line: _Line, *, deadline: float = 5.0) -> Liveness:
    return await confirm_live(
        line.send,
        line.expect,
        _render,
        _pattern,
        _fixed_markers,
        settle=0.0,
        probe_timeout=0.5,
        deadline=deadline,
    )


@pytest.mark.asyncio
async def test_a_probe_answered_first_time_sends_and_reads_once():
    line = _Line()
    assert await _confirm(line) is Liveness.CLEAN
    assert line.sent == [_render(_FIXED)]
    assert line.timeouts == [0.5]
    assert OTTO not in line.left()


@pytest.mark.asyncio
async def test_a_late_answer_is_read_off_the_line_by_the_closing_probe():
    """Probe 1 is answered only after probe 2 was sent; the closing read takes both answers."""
    line = _Line(answer_from=2)
    assert await _confirm(line) is Liveness.CLEAN
    assert len(line.sent) == 3
    assert _FIXED.end_prefix not in line.sent[2]
    assert OTTO not in line.left()


@pytest.mark.asyncio
async def test_three_late_answers_then_one_closing_probe():
    line = _Line(answer_from=3)
    assert await _confirm(line) is Liveness.CLEAN
    assert line.sent[:3] == [_render(_FIXED)] * 3
    assert len(line.sent) == 4
    assert OTTO not in line.left()


@pytest.mark.asyncio
async def test_a_lost_first_probe_needs_the_closing_probe_too():
    """Probe 1 flushed, probe 2 answered: with one marker a late answer cannot be ruled out."""
    line = _Line(unanswered=frozenset({1}))
    assert await _confirm(line) is Liveness.CLEAN
    assert len(line.sent) == 3
    assert OTTO not in line.left()


@pytest.mark.asyncio
async def test_the_closing_wait_is_what_is_left_of_the_deadline():
    line = _Line(answer_from=2)
    assert await _confirm(line, deadline=LONG_DEADLINE) is Liveness.CLEAN
    closing_wait = line.timeouts[-1]
    assert 0.5 < closing_wait <= LONG_DEADLINE


@pytest.mark.asyncio
async def test_an_unanswered_closing_probe_reports_the_line_unsettled(caplog):
    """Time runs out under the closing read: the shell answered, the line is not clean."""
    line = _Line(answer_from=2, unanswered=frozenset({3}))
    with caplog.at_level(logging.DEBUG, logger="otto"), stepped_loop_clock() as clock:
        probing = asyncio.ensure_future(_confirm(line, deadline=LONG_DEADLINE))

        async def closing_read() -> None:
            while len(line.timeouts) < 3:  # noqa: ASYNC110 — the fake sets no event to wait on
                await asyncio.sleep(0)

        try:
            await asyncio.wait_for(closing_read(), 5)
        finally:
            clock.advance()  # the closing read is waiting: the deadline runs out under it
        result = await asyncio.wait_for(probing, 5)
    assert result is Liveness.UNSETTLED
    assert len(line.sent) == 3
    assert [r for r in caplog.records if r.levelno > logging.DEBUG] == []


@pytest.mark.asyncio
async def test_no_time_left_at_the_match_sends_no_closing_probe():
    line = _Line(answer_from=2)
    with stepped_loop_clock() as clock:

        async def expect(pattern: re.Pattern[str], timeout: float) -> str:
            got = await line.expect(pattern, timeout)
            clock.advance()  # the answer came as the deadline ran out
            return got

        result = await confirm_live(
            line.send,
            expect,
            _render,
            _pattern,
            _fixed_markers,
            settle=0.0,
            probe_timeout=0.5,
            deadline=LONG_DEADLINE,
        )
    assert result is Liveness.UNSETTLED
    assert len(line.sent) == 2


@pytest.mark.asyncio
async def test_a_timeout_sending_the_closing_probe_never_probes_again():
    """A confirmed shell is not probed again as if it had not answered."""
    line = _Line(answer_from=2)

    async def send(text: str) -> None:
        if len(line.sent) == 2:
            raise asyncio.TimeoutError
        await line.send(text)

    result = await confirm_live(
        send,
        line.expect,
        _render,
        _pattern,
        _fixed_markers,
        settle=0.0,
        probe_timeout=0.5,
        deadline=5.0,
    )
    assert result is Liveness.UNSETTLED
    assert len(line.sent) == 2
