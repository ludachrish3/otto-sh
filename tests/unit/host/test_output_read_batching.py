"""One read of a command's output takes every complete line that is already there.

The read loop once ended a read at every line end, so a command that printed
50,000 lines made 50,000 reads, each one a search, a match, and a pass
through the loop. A chunk's lines are one read now. These tests count the
reads (never seconds), and hold everything else still: what a command
answers and what is logged of it are the same however its output was cut
into chunks.
"""

import asyncio
import re

import pytest

from otto.host.command_frame import BashFrame, CommandFrame, RawFrame, SessionMarkers
from otto.host.output_codec import (
    MAX_SEPARATOR_LEN,
    READ_CHUNK,
    PatternReader,
    ReadMatch,
    is_bounded,
)
from otto.host.session import ReplyEnd, ShellSession, _PatternReaderTransport
from otto.utils import Status
from tests._fixtures.fake_shell import probe_marker
from tests.unit.host._session_feed import identity_handshake_reply
from tests.unit.host.test_pattern_reader import _READERS, _Fed


class _ChunkSession(_PatternReaderTransport, ShellSession):
    """A session whose shell answers a command with the given chunks, one per transport read.

    ``MockSession`` hands over one byte per read, so no read of it ever has
    two lines at hand.
    """

    def __init__(self, command_frame: CommandFrame | None = None) -> None:
        super().__init__(command_frame=command_frame)
        self._arriving: asyncio.Queue[bytes] = asyncio.Queue()
        self.answer: list[bytes] = []
        self.reads = 0

    async def open_transport(self) -> None:
        self._reader = PatternReader(self._arriving.get)
        self.answer = [identity_handshake_reply(self._ready_marker).encode()]

    async def write_transport(self, data: str) -> None:
        for chunk in self.answer:
            self._arriving.put_nowait(chunk)
        self.answer = []
        if probe_marker(data) == self._recover_marker:
            self._arriving.put_nowait(f"{self._recover_marker}0__\n".encode())

    async def read_transport_match(self, *, pattern: re.Pattern[str]) -> ReadMatch:
        self.reads += 1
        assert self._reader is not None
        return await self._reader.read_transport_match(pattern)

    async def close(self) -> None:
        self._alive = False


async def _run(pieces_of, output: str, **kwargs):
    """Run a command that prints *output*; return its result, its logged lines and its reads."""
    session = _ChunkSession()
    await session._ensure_initialized()
    text = f"{session._begin_marker}\n{output}{session._end_marker_prefix}3__\n"
    session.answer = pieces_of(text.encode())
    session.reads = 0
    logged: list[str] = []
    result = await session.run_cmd(cmd="x", on_output=logged.append, timeout=20, **kwargs)
    return result, logged, session.reads


def _in_pieces(size: int):
    return lambda data: [data[i : i + size] for i in range(0, len(data), size)]


@pytest.mark.asyncio
async def test_a_chunk_of_lines_is_one_read() -> None:
    output = "".join(f"line {i}\n" for i in range(20_000))
    result, logged, reads = await _run(_in_pieces(READ_CHUNK), output)

    assert result.output == output.removesuffix("\n")
    assert result.retcode == 3
    assert logged == output.splitlines()
    # BEGIN's line, the END record, and for each chunk the line it was cut in
    # and the lines after it.
    chunks = len(output) // READ_CHUNK + 1
    assert reads <= 2 * chunks + 2


_HARD = [
    pytest.param("one\n\n\ntwo\r\n\r\n  three  \n", id="blank-and-crlf"),
    pytest.param("no line end", id="no-final-line-end"),
    pytest.param("a\nb\ntail before the record", id="text-before-the-record"),
    pytest.param("__init__\n__OTTO\n__OTTO_\n_\n__OTTO_nothex_END__0__\nz\n", id="like-a-marker"),
    pytest.param("é\n" * 40 + "\x1b[31mred\x1b[0m\n☃☃☃\n", id="multi-byte-and-escapes"),
    pytest.param("a\n" + "x" * 900 + "\n" + "_" * 900 + "\nb\n", id="lines-past-the-window"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("output", _HARD)
async def test_the_answer_and_the_log_are_the_same_however_the_output_is_cut(output: str) -> None:
    want_result, want_logged, _ = await _run(_in_pieces(1), output)

    def cut_at(place: int):
        def pieces_of(data: bytes) -> list[bytes]:
            at = 1 + place * (len(data) - 2) // 150  # never an empty piece: that is end of stream
            return [data[:at], data[at:]]

        return pieces_of

    in_two = [cut_at(place) for place in range(151)]
    for pieces_of in [lambda data: [data], *map(_in_pieces, (2, 7, 64, 300)), *in_two]:
        result, logged, _ = await _run(pieces_of, output)
        assert (result.status, result.retcode) == (Status.Failed, 3)
        assert result.output == want_result.output
        assert logged == want_logged


@pytest.mark.asyncio
async def test_a_printed_marker_prefix_is_read_the_same_however_the_output_is_cut() -> None:
    """A line of output that holds the session's own marker prefix ends the run of lines."""

    async def run(pieces_of):
        session = _ChunkSession()
        await session._ensure_initialized()
        prefix = session._markers.prefix
        output = f"a\nb\nsee {prefix} here\nc\n{prefix}\nd\n"
        text = f"{session._begin_marker}\n{output}{session._end_marker_prefix}0__\n"
        session.answer = pieces_of(text.encode())
        logged: list[str] = []
        result = await session.run_cmd(cmd="x", on_output=logged.append)
        # The session id, and so the prefix, differs between two sessions.
        return [line.replace(prefix, "<prefix>") for line in (result.output, *logged)]

    want = await run(_in_pieces(1))
    for pieces_of in [lambda data: [data], *map(_in_pieces, (3, 11, 40))]:
        assert await run(pieces_of) == want


@pytest.mark.asyncio
async def test_a_read_with_expects_still_ends_at_every_line() -> None:
    """An expect is offered its text line by line, so its reads are not batched."""
    output = "".join(f"line {i}\n" for i in range(50))
    result, logged, reads = await _run(lambda data: [data], output, expects=[("never", "x\n")])

    assert result.output == output.removesuffix("\n")
    assert logged == output.splitlines()
    assert reads == 50 + 2


@pytest.mark.asyncio
async def test_lines_that_arrived_before_a_timeout_are_in_its_result_and_its_log() -> None:
    session = _ChunkSession()
    await session._ensure_initialized()
    session.answer = [f"{session._begin_marker}\none\ntwo\nthr".encode()]
    logged: list[str] = []

    result = await session.run_cmd(cmd="x", on_output=logged.append, timeout=0.05)

    assert result.status is Status.Error
    assert result.output == "Command timed out after 0.05s\none\ntwo\nthr"
    assert logged[:2] == ["one", "two"]


def _lines_pattern() -> tuple[ShellSession, "re.Pattern[str]"]:
    session = _ChunkSession()
    pattern = session._output_lines_pattern(ReplyEnd())
    assert pattern is not None
    assert is_bounded(pattern)
    return session, pattern


@pytest.mark.asyncio
@pytest.mark.parametrize("build", _READERS)
@pytest.mark.parametrize("piece", [7, 4096, 100_000, 1 << 20])
async def test_every_reader_takes_whole_lines_and_stops_before_the_record(
    build, piece: int
) -> None:
    """Runs of lines far past the window and past telnetlib3's 64 KiB limit lose nothing.

    Each read ends at a line end or at the record, and the reads joined are
    the stream through the record: nothing after it is taken.
    """
    session, pattern = _lines_pattern()
    # About 2 kB for the seven-byte pieces, 200 kB for the others.
    count = 20 if piece == 7 else 2000
    lines = "".join(f"{i} {'y' * (i % 200)}\n" for i in range(count))
    long_line = "x" * (MAX_SEPARATOR_LEN * 2 if piece == 7 else 70_000) + "\n"
    record = f"{session._end_marker_prefix}0__"
    data = (lines + long_line + lines + "tail" + record + "\nafter\n").encode()
    adapter = await build(_Fed([data[i : i + piece] for i in range(0, len(data), piece)]))

    reads: list[str] = []
    while not reads or not reads[-1].endswith(record):
        reads.append(await adapter.read_transport_until(pattern=pattern))
        assert reads[-1].endswith(("\n", record))

    assert "".join(reads) == lines + long_line + lines + "tail" + record
    assert await adapter.read_transport_until(pattern=re.compile("after\n")) == "\nafter\n"


class _OwnEndFrame(BashFrame):
    """A frame whose END record is not looked for by the session's marker prefix."""

    def end_pattern(self, m: SessionMarkers) -> re.Pattern[str]:
        return re.compile(r"(?:^|\n)" + re.escape(m.end_prefix) + r"(\d+)__")


def test_reads_that_cannot_be_batched_have_no_lines_pattern() -> None:
    """A prompt is matched in the line in progress; a record of another shape could be run past."""
    assert _ChunkSession()._output_lines_pattern(ReplyEnd(prompt=re.compile("> "))) is None
    assert _ChunkSession(_OwnEndFrame())._output_lines_pattern(ReplyEnd()) is None
    assert _ChunkSession(RawFrame())._output_lines_pattern(ReplyEnd()) is None
