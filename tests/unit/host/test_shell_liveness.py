"""Unit tests for the shared shell-liveness confirmation loop."""

import asyncio
import re

import pytest

from otto.host import shell_liveness
from otto.host.command_frame import SessionMarkers
from otto.host.shell_liveness import confirm_live
from tests._fixtures.clock import LONG_DEADLINE, stepped_loop_clock

_FIXED = SessionMarkers.for_session(session_id="cafef00d")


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


@pytest.mark.asyncio
async def test_confirms_on_first_probe():
    io = _FakeIO(fail_times=0)
    ok = await confirm_live(
        io.send,
        io.expect,
        _render,
        _pattern,
        _FIXED,
        settle=0.0,
        probe_timeout=0.5,
        deadline=5.0,
    )
    assert ok is True
    assert len(io.sent) == 1


@pytest.mark.asyncio
async def test_resends_past_timeouts_then_confirms():
    io = _FakeIO(fail_times=2)
    ok = await confirm_live(
        io.send,
        io.expect,
        _render,
        _pattern,
        _FIXED,
        settle=0.0,
        probe_timeout=0.5,
        deadline=5.0,
    )
    assert ok is True
    assert len(io.sent) == 3  # two resends + the one that landed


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
                _FIXED,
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
    assert ok is False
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
        _FIXED,
        settle=0.3,
        probe_timeout=0.5,
        deadline=5.0,
    )
    assert events[0] == "sleep:0.3"  # settle happens BEFORE the first send
    assert "send" in events


@pytest.mark.asyncio
async def test_a_late_answer_to_an_earlier_probe_confirms():
    """A shell slower than the probe window answers the first send during a later wait (#1904).

    Every resend waits for the same marker, so that answer confirms the shell;
    a resend waiting only for a fresh marker of its own would read past it.
    """
    replies: asyncio.Queue[str] = asyncio.Queue()
    sent: list[str] = []
    waited: list[re.Pattern[str]] = []

    async def send(text: str) -> None:
        sent.append(text)
        if len(sent) == 2:  # the answer to the FIRST send arrives only now
            replies.put_nowait(f"{_FIXED.end_prefix}0__")

    async def expect(pattern: re.Pattern[str], timeout: float) -> str:
        waited.append(pattern)
        if replies.empty():
            raise asyncio.TimeoutError
        reply = replies.get_nowait()
        assert pattern.search(reply), f"{pattern.pattern!r} reads past {reply!r}"
        return reply

    ok = await confirm_live(
        send, expect, _render, _pattern, _FIXED, settle=0.0, probe_timeout=0.5, deadline=5.0
    )
    assert ok is True
    assert sent == [_render(_FIXED)] * 2, "every resend carries the same markers"
    assert len(set(waited)) == 1
