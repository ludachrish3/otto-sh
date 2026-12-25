"""A console with a small receive buffer: BEGIN is typed alone, the rest once it is answered."""

import asyncio

import pytest
from typing_extensions import override

from otto.host.command_frame import (
    BashFrame,
    CommandFrame,
    ExecInput,
    SessionMarkers,
    ZephyrFrame,
    ZephyrSerialFrame,
    register_command_frame,
)
from tests.unit.host._session_feed import handshake_reply
from tests.unit.host.test_session_output_buffering import FrameMockSession

_RING = 64
"""Zephyr's default ``CONFIG_SHELL_BACKEND_SERIAL_RX_RING_BUFFER_SIZE``."""

_COMMAND = "definitely_not_a_zephyr_command"


class _SmallRingGuest(FrameMockSession):
    """A Zephyr UART shell: what is typed while it answers a line waits in a 64-byte buffer.

    The shell takes what arrives while it is idle. From the first line end of
    a write it is busy answering, so of what follows in that write only the
    first 64 bytes are kept.
    """

    def __init__(self, command_frame: CommandFrame) -> None:
        super().__init__(command_frame=command_frame)
        self.dropped = ""
        self._line = ""
        self.answer_handshake = False

    @override
    async def write_transport(self, *, data: str) -> None:
        self.written.append(data)
        if self.answer_handshake:
            self.answer_handshake = False
            self.feed(handshake_reply(self._frame, self._ready_marker))
            return
        idle, end, waiting = data.partition("\r")
        self.dropped += waiting[_RING:]
        *lines, self._line = (self._line + idle + end + waiting[:_RING]).split("\r")
        for line in lines:
            self.feed(self._answer(line))

    def _answer(self, line: str) -> str:
        if line == "retval":
            return "\r\n-8\r\n~$ "
        return f"\r\n{line}: command not found\r\n~$ "


async def _no_stop(**_kw: object) -> None:
    return None


async def _opened(
    frame: CommandFrame, guest: type[_SmallRingGuest] = _SmallRingGuest
) -> _SmallRingGuest:
    s = guest(frame)
    await s.open_transport()
    s.answer_handshake = True
    await s._ensure_initialized()
    s.written.clear()
    return s


@pytest.mark.asyncio
async def test_a_serial_zephyr_command_reaches_a_guest_with_a_small_buffer_whole():
    s = await _opened(ZephyrSerialFrame())
    result = await s.run_cmd(cmd=_COMMAND, timeout=5)
    assert s.dropped == ""
    assert (result.output, result.retcode) == (f"{_COMMAND}: command not found", -8)
    m = s._markers
    assert s.written == [f"{m.begin}\r", f"{_COMMAND}\rretval\r{m.end_prefix}\r"]


@pytest.mark.asyncio
async def test_control_a_command_typed_whole_loses_its_end_marker_in_that_guest(monkeypatch):
    """The guest above does lose bytes: the same command in one write never ends."""
    s = await _opened(ZephyrFrame())
    monkeypatch.setattr(s, "_stop_under_bound", _no_stop)
    result = await s.run_cmd(cmd=_COMMAND, timeout=0.3)
    assert result.timed_out
    assert s.dropped != ""


class _HeldGuest(_SmallRingGuest):
    """The small-buffer guest, answering a typed BEGIN line only once ``release`` is set."""

    def __init__(self, command_frame: CommandFrame) -> None:
        super().__init__(command_frame)
        self.asked = asyncio.Event()
        self.recovered = False

    @override
    async def write_transport(self, *, data: str) -> None:
        held = data == f"{self._markers.begin}\r" and not self.asked.is_set()
        if held:
            self.written.append(data)
            self.asked.set()
            return
        if data == self._frame.recover(self._markers):
            self.written.append(data)
            self.recovered = True
            self.feed(f"\r\n{self._markers.recover}: command not found\r\n~$ ")
            return
        await super().write_transport(data=data)


@pytest.mark.asyncio
@pytest.mark.parametrize("end", ["timeout", "cancel"])
async def test_a_begin_line_never_answered_leaves_the_command_untyped_and_the_session_usable(
    end: str,
):
    s = await _opened(ZephyrSerialFrame(), _HeldGuest)
    typed: list[str] = []
    run = asyncio.ensure_future(
        s.run_cmd(
            cmd=_COMMAND,
            timeout=0.3 if end == "timeout" else 30,
            exec_input=ExecInput(stdin_eof=True, on_typed=lambda: typed.append(_COMMAND)),
        )
    )
    await asyncio.wait_for(s.asked.wait(), 5)
    if end == "timeout":
        assert (await run).timed_out
    else:
        run.cancel()
        with pytest.raises(asyncio.CancelledError):
            await run
    assert not any(_COMMAND in data for data in s.written)
    assert typed == []
    again = await s.run_cmd(cmd=_COMMAND, timeout=5)
    assert s.recovered
    assert (again.output, again.retcode) == (f"{_COMMAND}: command not found", -8)


@pytest.mark.asyncio
async def test_progress_and_the_typed_notice_belong_to_the_command_not_the_begin_line():
    s = await _opened(ZephyrSerialFrame())
    events: list[tuple[str, bool]] = []
    write = s.write_transport

    async def recording(*, data: str) -> None:
        events.append((data.partition("\r")[0], s._write_progress is not None))
        await write(data=data)

    s.write_transport = recording  # type: ignore[method-assign]
    await s.run_cmd(
        cmd=_COMMAND,
        timeout=5,
        write_progress=lambda _done, _total: None,
        exec_input=ExecInput(stdin_eof=True, on_typed=lambda: events.append(("typed", False))),
    )
    assert events == [(s._markers.begin, False), (_COMMAND, True), ("typed", False)]
    assert s._write_progress is None


@pytest.mark.asyncio
async def test_an_end_marker_that_comes_before_the_command_is_typed_is_not_its_end(monkeypatch):
    """BEGIN's answer glued to an END: the command never ran, so it never succeeds."""
    s = await _opened(ZephyrSerialFrame())
    m = s._markers
    monkeypatch.setattr(s, "_answer", lambda _line: f"{m.begin}: \r~$ 0 {m.end_prefix}: \r\n")
    monkeypatch.setattr(s, "_stop_under_bound", _no_stop)
    result = await s.run_cmd(cmd=_COMMAND, timeout=5)
    assert result.timed_out
    assert s.written == [f"{m.begin}\r"]


class _SetupLineFrame(ZephyrSerialFrame):
    """A frame that types a line of its own ahead of BEGIN."""

    @override
    def frame(self, cmd: str, *, m: SessionMarkers) -> str:
        return f"shell colors off\r{super().frame(cmd, m=m)}"


@pytest.mark.asyncio
async def test_a_payload_that_does_not_open_with_begin_is_typed_whole():
    s = await _opened(_SetupLineFrame())
    result = await s.run_cmd(cmd="ab", timeout=5)
    assert (result.output, result.retcode) == ("ab: command not found", -8)
    assert len(s.written) == 1


class _OwnBeginFrame(ZephyrSerialFrame):
    """Finds BEGIN's answer in a line without its ending, never in the line as it arrives."""

    @override
    def marks_begin(self, data: str, *, m: SessionMarkers) -> bool:
        return data.endswith(f"{m.begin}: command not found")


class _OptedInFrame(_OwnBeginFrame):
    types_begin_first = True

    @override
    def marks_begin(self, data: str, *, m: SessionMarkers) -> bool:
        return m.begin in data


@pytest.mark.asyncio
@pytest.mark.parametrize(("frame", "writes"), [(_OwnBeginFrame, 1), (_OptedInFrame, 2)])
async def test_a_frame_with_its_own_marks_begin_is_typed_whole_until_it_opts_in(
    frame: type[ZephyrSerialFrame], writes: int
):
    s = await _opened(frame())
    result = await s.run_cmd(cmd="ab", timeout=5)
    assert (result.output, result.retcode) == ("ab: command not found", -8)
    assert len(s.written) == writes


def test_only_the_serial_zephyr_frame_types_its_begin_line_first():
    assert ZephyrSerialFrame.types_begin_first is True
    assert not any(f.types_begin_first for f in (CommandFrame, BashFrame, ZephyrFrame))


def test_registration_refuses_a_value_that_is_not_a_bool():
    class Wrong(ZephyrSerialFrame):
        type_name = "wrong"
        types_begin_first = "false"  # type: ignore[assignment]

    with pytest.raises(TypeError, match="types_begin_first must be a bool, got 'false'"):
        register_command_frame("wrong", Wrong)
