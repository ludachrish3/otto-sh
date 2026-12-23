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
from tests.unit.host._liveness_io import FIXED as _FIXED
from tests.unit.host._liveness_io import FakeIO as _FakeIO
from tests.unit.host._liveness_io import fixed_markers as _fixed_markers
from tests.unit.host._liveness_io import pattern as _pattern
from tests.unit.host._liveness_io import render as _render

OTTO = "__OTTO_"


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
@pytest.mark.usefixtures("virtual_clock")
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


def _sized(size: int):
    """A render whose probe is *size* bytes, like a handshake line of that length."""

    def render(m: SessionMarkers) -> str:
        return _render(m).rstrip("\n").ljust(size - 1, "#") + "\n"

    return render


class _Scripted:
    """send/expect fake on a clock of its own: each read does what *script* says next.

    ``"late"`` waits out the read's whole timeout and times out, ``"again"``
    raises :class:`~otto.host.shell_liveness.ProbeAgain` at once, ``"match"``
    answers. Past the script's end every read is ``"late"``. The time of each
    send, each read's timeout and each pattern are kept. The clock moves only
    when a read waits, so the times are exact.
    """

    def __init__(self, script: "list[str]") -> None:
        self._script = list(script)
        self.now = 0.0
        self.sent: list[str] = []
        self.sent_at: list[float] = []
        self.timeouts: list[float] = []
        self.wanted: list[str] = []

    async def send(self, text: str) -> None:
        self.sent.append(text)
        self.sent_at.append(round(self.now, 2))

    async def expect(self, wanted: re.Pattern[str], timeout: float) -> str:
        self.timeouts.append(round(timeout, 2))
        self.wanted.append(wanted.pattern)
        step = self._script.pop(0) if self._script else "late"
        if step == "late":
            self.now += timeout
            raise asyncio.TimeoutError
        if step == "again":
            raise shell_liveness.ProbeAgain("probe again")
        return "matched"


async def _scripted(script: "list[str]", size: int, new_markers=_fixed_markers, deadline=10.0):
    io = _Scripted(script)
    loop = asyncio.get_running_loop()
    loop.time = lambda: io.now  # type: ignore[method-assign]  # the fake's clock is the loop's
    try:
        result = await confirm_live(
            io.send,
            io.expect,
            _sized(size),
            _pattern,
            new_markers,
            settle=0.0,
            probe_timeout=0.5,
            deadline=deadline,
        )
    finally:
        del loop.time
    return io, result


@pytest.mark.asyncio
async def test_unanswered_probes_together_fit_the_terminal_input_queue():
    """A shell that reads nothing is sent only as many probes as its input queue holds.

    One more would be cut by the queue's end, and a probe cut inside a compound
    command leaves the shell at a continuation prompt that swallows every later line.
    """
    io, result = await _scripted([], 890)
    assert result is Liveness.DEAD
    assert len(io.sent) == 4
    assert sum(len(s.encode()) for s in io.sent) <= shell_liveness.INPUT_QUEUE_BYTES < 5 * 890
    # The second after one interval. The third after four intervals, not the
    # third of the 9.5 s left that an even spread would give; the fourth
    # halfway through what is left then, and its read waits to the deadline.
    assert io.sent_at == [0.0, 0.5, 2.5, 6.25]
    assert io.timeouts == [0.5, 2.0, 3.75, 3.75]


@pytest.mark.parametrize(
    ("deadline", "sent_at"),
    [
        (3.0, [0.0, 0.5, 1.33, 2.17]),  # an even spread of a short deadline
        (10.0, [0.0, 0.5, 2.5, 6.25]),
        (30.0, [0.0, 0.5, 2.5, 10.5]),  # each wait at most four times the last
    ],
)
@pytest.mark.asyncio
async def test_the_probes_that_fit_are_spread_over_the_deadline_given(deadline, sent_at):
    """A longer deadline moves the later probes later: it reaches a later flush of the line."""
    io, result = await _scripted([], 890, deadline=deadline)
    assert result is Liveness.DEAD
    assert io.sent_at == sent_at


@pytest.mark.asyncio
async def test_a_shell_that_discards_its_first_seconds_of_input_is_still_reached():
    """A login that flushes the line 1.8 s in loses two probes; the third is answered."""
    io, result = await _scripted(["late", "late", "match", "match"], 890)
    assert result is Liveness.CLEAN
    assert io.sent_at == [0.0, 0.5, 2.5, 2.5]  # the three, then the closing probe
    assert _FIXED.end_prefix not in io.sent[3]


@pytest.mark.asyncio
async def test_a_stalled_shell_answers_the_probes_that_fit_and_the_closing_one():
    io, result = await _scripted(["late", "late", "late", "match", "match"], 890)
    assert result is Liveness.CLEAN
    assert io.sent[:4] == [_sized(890)(_FIXED)] * 4
    assert len(io.sent) == 5
    assert _FIXED.end_prefix not in io.sent[4]


@pytest.mark.asyncio
async def test_once_no_probe_fits_the_last_one_sent_is_waited_for():
    made: list[SessionMarkers] = []

    def fresh() -> SessionMarkers:
        made.append(shell_liveness.probe_markers())
        return made[-1]

    io, result = await _scripted(["late", "match"], 3000, fresh)
    assert result is Liveness.CLEAN
    # One fits. The read that only waits asks for the answer to the probe SENT,
    # not to the markers taken for a second that was never sent, and has all
    # that is left of the deadline.
    assert len(io.sent) == 1
    assert len(made) == 2
    assert io.wanted == [_pattern(made[0]).pattern] * 2
    assert io.timeouts == [0.5, 9.5]


@pytest.mark.asyncio
async def test_a_read_that_asks_for_a_new_probe_gets_one_when_none_would_fit():
    """A credential prompt that took the waiting probe as its answer: probing starts over."""
    io, result = await _scripted(["late", "again", "match", "match"], 3000)
    assert result is Liveness.CLEAN
    # One probe, the wait, then a second at once with the first wait again,
    # and the closing probe after its answer.
    assert io.sent_at == [0.0, 0.5, 0.5]
    assert io.timeouts[:3] == [0.5, 9.5, 0.5]


@pytest.mark.asyncio
async def test_asking_for_a_new_probe_starts_the_count_and_the_wait_over():
    io, result = await _scripted(["late", "late", "again", "late", "match", "match"], 890)
    assert result is Liveness.CLEAN
    # Three are waiting when the read asks again at 2.5 s. The fourth goes at
    # once and is waited for one interval, and the fifth for four of them.
    assert io.sent_at[:5] == [0.0, 0.5, 2.5, 2.5, 3.0]
    assert io.timeouts[3:5] == [0.5, 2.0]


@pytest.mark.asyncio
async def test_after_starting_over_the_waits_share_what_is_left_of_the_deadline():
    """Asked again 6.25 s in, the new probes share the 3.25 s left, not the ten of the start."""
    script = ["late", "late", "late", "again", "late", "match", "match"]
    io, result = await _scripted(script, 890)
    assert result is Liveness.CLEAN
    assert io.sent_at[:6] == [0.0, 0.5, 2.5, 6.25, 6.25, 6.75]
    # One interval for the first after the reset; then a third of the 3.25 s
    # left, which is less than the four intervals the growth would allow.
    assert io.timeouts[4:6] == [0.5, 1.08]


@pytest.mark.asyncio
async def test_an_answer_while_only_waiting_still_needs_the_closing_probe():
    """Two probes with one marker set fit; the answer read after them may be the first's."""
    io, result = await _scripted(["late", "late", "match", "match"], 2000)
    assert result is Liveness.CLEAN
    assert io.sent[:2] == [_sized(2000)(_FIXED)] * 2
    assert len(io.sent) == 3
    assert _FIXED.end_prefix not in io.sent[2]


@pytest.mark.parametrize(("size", "fit"), [(1365, 3), (1366, 2)])
@pytest.mark.asyncio
async def test_probes_that_fill_the_queue_exactly_all_fit(size, fit):
    io, result = await _scripted([], size)
    assert result is Liveness.DEAD
    assert len(io.sent) == fit


@pytest.mark.asyncio
async def test_a_deadline_with_no_end_still_sends_the_probes_that_fit():
    io, result = await _scripted(["late", "late", "match", "match"], 890, deadline=float("inf"))
    assert result is Liveness.CLEAN
    assert io.sent_at == [0.0, 0.5, 2.5, 2.5]


@pytest.mark.asyncio
async def test_a_probe_longer_than_the_queue_is_still_sent_once():
    io, result = await _scripted([], shell_liveness.INPUT_QUEUE_BYTES + 100)
    assert result is Liveness.DEAD
    assert len(io.sent) == 1


@pytest.mark.asyncio
async def test_short_probes_are_sent_every_interval_until_the_deadline():
    """Probes that could not fill the queue by the deadline keep the fixed interval."""
    io, result = await _scripted(["late"] * 6 + ["match", "match"], 40)
    assert result is Liveness.CLEAN
    assert io.sent_at[:7] == [0.0, 0.5, 1.0, 1.5, 2.0, 2.5, 3.0]
    assert len(io.sent) == 8  # seven probes and the closing one
