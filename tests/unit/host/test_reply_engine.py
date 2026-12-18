"""The one read of a framed reply (``ShellSession._read_reply``), driven directly."""

import asyncio
import re
from collections import deque

import pytest
from pydantic import SecretStr
from telnetlib3.stream_reader import TelnetReader

from otto.host.host import CredentialExpect
from otto.host.output_codec import ReadMatch
from otto.host.session import (
    _PROMPT,
    ExecOutput,
    LocalSession,
    Reply,
    ReplyEnd,
    ShellSession,
    TelnetSession,
    _read_kind,
)
from otto.host.terminal_mapping import UNMEASURED, Measurement
from tests._fixtures.dialect_shell import DialectShell, DialectStreamSession, opened_stream_session
from tests._fixtures.fake_shell import end_record
from tests.unit.host._telnet_fakes import stream_client

# A line the fake bash shell prints nothing for: the reply is what a test feeds.
PAYLOAD = "x\n"


def _begin(s: DialectStreamSession) -> str:
    return f"{s.markers.begin}\n"


def _end(s: DialectStreamSession, code: int) -> str:
    return end_record(s.markers, code) + "\n"


async def _read(
    s: DialectStreamSession, sink: list[str], end: ReplyEnd | None = None, *, expects=None
) -> Reply:
    return await s._read_reply(
        PAYLOAD,
        end or ReplyEnd(),
        expects=expects,
        read=ExecOutput(),
        line_log=s._line_log(sink.append),
    )


def _app_end(prompt: str) -> ReplyEnd:
    """How a bare launch's read ends: at *prompt*, with no END record and no BEGIN line."""
    return ReplyEnd(record=False, prompt=re.compile(prompt), gated=False)


async def _read_to_prompt(
    s: DialectStreamSession, sink: list[str], end: ReplyEnd, *, expects=None
) -> tuple[Reply, list[str]]:
    """Read as a launch reads (its line log as ``_run_bounded`` makes it), then finish its log.

    Returns the reply and what *sink* held when the read returned, before
    the log was finished as ``_launch_cmd`` finishes it.
    """
    if end.gated:
        line_log = s._line_log(sink.append)
    else:
        line_log = s._line_log(sink.append, begun=True, clean=False)
    reply = await s._read_reply(PAYLOAD, end, expects=expects, read=ExecOutput(), line_log=line_log)
    at_return = list(sink)
    s._log_rest(line_log, sink.append, ended=reply.final_lines, tail=reply.tail, value=None)
    return reply, at_return


def _sink_before_each_read(monkeypatch, s: DialectStreamSession, sink: list[str]):
    """Record what *sink* holds as each read of *s* starts."""
    seen: list[list[str]] = []
    reads = s.read_transport_until

    async def read_transport_until(pattern):
        seen.append(list(sink))
        return await reads(pattern=pattern)

    monkeypatch.setattr(s, "read_transport_until", read_transport_until)
    return seen


def _scripted_reads(monkeypatch, s: DialectStreamSession, *reads: str) -> None:
    """Make each read of *s* return the next of *reads*, whatever its pattern."""
    queued = list(reads)

    async def read_transport_until(pattern):
        if not queued:
            raise asyncio.TimeoutError("nothing scripted")
        return queued.pop(0)

    monkeypatch.setattr(s, "read_transport_until", read_transport_until)


@pytest.mark.asyncio
async def test_a_command_s_read_ends_at_the_end_record():
    s = await opened_stream_session()
    for chunk in (_begin(s), "one\n", "two", _end(s, 3)):
        s.feed(chunk)
    sink: list[str] = []
    reply = await _read(s, sink)
    assert reply.began
    assert reply.record is not None
    assert reply.record.startswith("two")
    assert reply.tail == "two"
    assert reply.body == ""
    assert reply.final_lines == []
    assert sink == ["one"]  # logged in the loop, so not in final_lines
    assert s.shell.writes[-1] == PAYLOAD


@pytest.mark.asyncio
async def test_text_before_begin_is_not_output_and_is_not_answered():
    s = await opened_stream_session()
    for chunk in ("echo password:\n", _begin(s), _end(s, 0)):
        s.feed(chunk)
    sink: list[str] = []
    reply = await _read(s, sink, expects=[("password:", "secret\n")])
    assert reply.began
    assert "secret\n" not in s.shell.writes
    assert sink == []


@pytest.mark.asyncio
async def test_the_same_pattern_after_begin_is_answered():
    s = await opened_stream_session()
    for chunk in (_begin(s), "password:", _end(s, 0)):
        s.feed(chunk)
    reply = await _read(s, [], expects=[("password:", "secret\n")])
    assert reply.began
    assert s.shell.writes.count("secret\n") == 1


@pytest.mark.asyncio
async def test_each_complete_line_is_logged_before_the_next_read(monkeypatch):
    s = await opened_stream_session()
    for chunk in (_begin(s), "one\n", "two\n", _end(s, 0)):
        s.feed(chunk)
    sink: list[str] = []
    seen = _sink_before_each_read(monkeypatch, s, sink)
    await _read(s, sink)
    assert seen == [[], [], ["one"], ["one", "two"]]


@pytest.mark.asyncio
async def test_an_exception_in_the_loop_logs_the_complete_lines_held():
    s = await opened_stream_session()
    # A BEGIN line that still ends in the terminal's CR once folded: the log
    # holds each newest line until the next one, or the end, settles it.
    for chunk in (f"{s.markers.begin}\r\r\n", "one\r\r\n", "tw"):
        s.feed(chunk)
    s.block_when_silent = True
    sink: list[str] = []
    task = asyncio.ensure_future(_read(s, sink))
    await s.blocked.wait()
    assert sink == []  # "one" is held
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    # Logged by the stop, its final CR unsettled and so kept.
    assert sink == ["one\r"]


@pytest.mark.asyncio
async def test_a_refused_caller_pattern_writes_nothing():
    s = await opened_stream_session()
    writes = len(s.shell.writes)
    with pytest.raises(ValueError, match=r"'abc\(\?i\)d'"):
        await _read(s, [], expects=[("abc(?i)d", "1\n")])
    assert len(s.shell.writes) == writes


@pytest.mark.asyncio
async def test_begin_and_end_in_one_read_leave_the_lines_for_the_finisher(monkeypatch):
    s = await opened_stream_session()
    one_read = f"{_begin(s)}out\n{end_record(s.markers, 0)}"
    _scripted_reads(monkeypatch, s, one_read)
    sink: list[str] = []
    reply = await _read(s, sink)
    assert not reply.began  # the END check comes first
    assert reply.read.raw() == one_read
    assert reply.final_lines == [_begin(s), "out\n"]
    assert reply.tail == ""
    assert sink == []


# --- A prompt is one alternative of the line-by-line read ---


@pytest.mark.asyncio
async def test_a_prompt_ends_the_read_and_what_follows_stays_unread():
    s = await opened_stream_session()
    for chunk in ("banner\r\n", "app> ", "stray"):
        s.feed(chunk)
    sink: list[str] = []
    reply, _ = await _read_to_prompt(s, sink, _app_end(r"app> \Z"))
    assert reply.record is None
    assert reply.began
    assert reply.tail == ""
    assert sink == ["banner"]
    assert await s.read_transport_until(pattern=re.compile("stray")) == "stray"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "lead",
    ["\x1b[1;32m", "\x1b[?2004h", "\x1b]0;title\x07\x1b[?2004h\x1b(B"],
    ids=["colour", "private-mode", "title-mode-charset"],
)
async def test_only_escape_sequences_before_a_prompt_are_not_output(lead: str):
    s = await opened_stream_session()
    s.feed(f"banner\r\n{lead}app> ")
    sink: list[str] = []
    reply, _ = await _read_to_prompt(s, sink, _app_end(r"app> \Z"))
    assert reply.tail == ""
    assert sink == ["banner"]


@pytest.mark.asyncio
async def test_text_before_a_prompt_behind_a_sequence_is_still_output():
    s = await opened_stream_session()
    s.feed("banner\r\nreal \x1b[?2004happ> ")
    sink: list[str] = []
    reply, _ = await _read_to_prompt(s, sink, _app_end(r"app> \Z"))
    assert reply.tail.startswith("real ")


@pytest.mark.asyncio
async def test_prompt_text_inside_a_finished_line_is_output():
    s = await opened_stream_session()
    s.feed("x >>> y\n>>> ")
    sink: list[str] = []
    reply, _ = await _read_to_prompt(s, sink, _app_end(r">>> \Z"))
    assert reply.record is None
    assert reply.tail == ""
    assert sink == ["x >>> y"]


@pytest.mark.asyncio
async def test_a_dollar_prompt_does_not_take_a_finished_line():
    s = await opened_stream_session()
    s.feed("app> \nmore\napp> ")
    sink: list[str] = []
    reply, _ = await _read_to_prompt(s, sink, _app_end(r"app> $"))
    assert reply.record is None
    assert sink == ["app> ", "more"]


@pytest.mark.asyncio
async def test_a_prompt_with_a_lookahead_or_a_backreference_keeps_its_meaning_beside_expects():
    s = await opened_stream_session()
    for chunk in ("ab-cd> \n", "ab-ab> "):
        s.feed(chunk)
    sink: list[str] = []
    reply, _ = await _read_to_prompt(
        s, sink, _app_end(r"(\w+)-\1> \Z"), expects=[("never: ", "answer\n")]
    )
    assert reply.record is None
    assert sink == ["ab-cd> "]  # "ab-cd> " did not end the read; "ab-ab> " did
    assert "answer\n" not in s.shell.writes


@pytest.mark.asyncio
async def test_a_read_an_expect_ended_is_answered_and_is_not_the_prompt():
    s = await opened_stream_session()
    for chunk in ("Password: ", "\n", "done: "):
        s.feed(chunk)
    sink: list[str] = []
    reply, _ = await _read_to_prompt(
        s, sink, _app_end(r": \Z"), expects=[(r"word: \Z", "secret\n")]
    )
    assert s.shell.writes.count("secret\n") == 1
    assert reply.record is None
    assert reply.tail == "done"
    assert sink == ["Password: ", "done"]


@pytest.mark.asyncio
async def test_an_expect_that_differs_from_the_prompt_only_by_what_follows_is_told_apart():
    s = await opened_stream_session()
    for chunk in ("AB", "\nA"):
        s.feed(chunk)
    reply, _ = await _read_to_prompt(s, [], _app_end(r"A\Z"), expects=[("A", "1\n")])
    assert s.shell.writes.count("1\n") == 1  # "AB": the expect, not the prompt
    assert reply.record is None  # the final "A" is the prompt

    s = await opened_stream_session()
    s.feed("AB")
    reply, _ = await _read_to_prompt(s, [], _app_end(r"A(?=B)"), expects=[("A", "1\n")])
    assert "1\n" not in s.shell.writes  # the prompt is the first alternative
    assert reply.record is None
    assert s._reader.unmatched == "B"


@pytest.mark.asyncio
async def test_a_prompt_whose_match_spans_lines_is_cut_at_its_last_line_break():
    s = await opened_stream_session()
    s.feed("banner\napp> ")
    sink: list[str] = []
    reply, at_return = await _read_to_prompt(s, sink, _app_end(r"(?s).*app> \Z"))
    assert reply.record is None
    assert reply.final_lines == []  # "banner" went through the loop as a line of its own
    assert reply.tail == ""
    assert at_return == ["banner"]
    assert sink == ["banner"]


class _UntilOnly(DialectStreamSession):
    """A subclass that overrides only ``read_transport_until``: every read goes through it."""

    async def read_transport_until(self, pattern: re.Pattern[str]) -> str:
        assert self._reader is not None
        return await self._reader.read_transport_until(pattern)


@pytest.mark.asyncio
async def test_a_transport_with_only_read_transport_until_still_reads_a_prompt():
    s = _UntilOnly(DialectShell())
    await s._ensure_initialized()
    for chunk in ("banner\r\n", "app> "):
        s.feed(chunk)
    sink: list[str] = []
    reply, _ = await _read_to_prompt(s, sink, _app_end(r"app> \Z"))
    assert reply.record is None
    assert reply.tail == ""
    assert sink == ["banner"]


@pytest.mark.asyncio
async def test_the_telnet_transport_reports_the_match_in_decoded_offsets():
    def session(reader: TelnetReader) -> TelnetSession:
        writer = object()
        return TelnetSession(reader=reader, writer=writer, client=stream_client(reader, writer))

    reader = TelnetReader()
    reader.feed_data("h\N{LATIN SMALL LETTER E WITH ACUTE}llo> ".encode())
    matched = await session(reader).read_transport_match(pattern=re.compile("(?P<p>> )"))
    assert matched.data == "h\N{LATIN SMALL LETTER E WITH ACUTE}llo> "
    assert matched.start == 5  # the str index; the bytes index is 6
    assert matched.names == frozenset({"p"})

    # What follows the match decides it, as it decided telnetlib3's own search.
    reader = TelnetReader()
    reader.feed_data(b"AB")
    matched = await session(reader).read_transport_match(pattern=re.compile(r"A\Z|(?P<e>A)"))
    assert (matched.data, matched.start, matched.names) == ("A", 0, frozenset({"e"}))


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["sentinel", "newline", "expect_0", "expect_7"])
async def test_a_prompt_group_named_like_otto_s_is_refused_before_anything_is_typed(name):
    s = await opened_stream_session()
    writes = len(s.shell.writes)
    end = ReplyEnd(prompt=re.compile(rf"(?P<{name}>app)> \Z"))
    with pytest.raises(ValueError, match=name):
        await _read(s, [], end)
    assert len(s.shell.writes) == writes
    for framed in (True, False):
        with pytest.raises(ValueError, match=name):
            await s._launch_cmd(cmd="app", started=end.prompt, framed=framed, timeout=5.0)
        assert len(s.shell.writes) == writes
        assert not s._needs_recovery  # an idle session nothing was typed into


@pytest.mark.asyncio
async def test_the_prompt_is_never_logged_and_text_before_it_is_logged_at_the_end():
    s = await opened_stream_session()
    s.feed("partial app> ")
    sink: list[str] = []
    reply, at_return = await _read_to_prompt(s, sink, _app_end(r"app> \Z"))
    assert reply.tail == "partial "
    assert at_return == []
    assert sink == ["partial "]


@pytest.mark.asyncio
async def test_an_unmeasured_line_ending_holds_the_newest_line_without_begin(monkeypatch):
    s = await opened_stream_session()
    s._terminal = Measurement(UNMEASURED, calibrated=False)
    for chunk in ("one\r\n", "two\r\n", "app> "):
        s.feed(chunk)
    sink: list[str] = []
    seen = _sink_before_each_read(monkeypatch, s, sink)
    await _read_to_prompt(s, sink, _app_end(r"app> \Z"))
    assert seen == [[], [], ["one\r"]]  # each newest line waits for the next, or the end
    assert sink == ["one\r", "two"]


@pytest.mark.asyncio
async def test_a_bracketed_launch_takes_no_prompt_before_begin():
    s = await opened_stream_session()
    for chunk in ("vagrant@fake:~$ > ", _begin(s), "Welcome\n", "> "):
        s.feed(chunk)
    sink: list[str] = []
    reply, _ = await _read_to_prompt(s, sink, ReplyEnd(prompt=re.compile("> ")))
    assert reply.began
    assert reply.record is None
    assert sink == ["Welcome"]
    assert s._reader.unmatched == ""


@pytest.mark.asyncio
async def test_an_end_record_ends_a_bracketed_launch_whatever_the_prompt_matched():
    s = await opened_stream_session()
    s.feed(_begin(s) + "mysql> bye\n" + _end(s, 0))
    sink: list[str] = []
    reply = await _read(s, sink, ReplyEnd(prompt=re.compile(r"(?s)mysql> .*")))
    assert reply.record == end_record(s.markers, 0)
    assert reply.final_lines == []
    assert reply.tail == ""
    assert sink == ["mysql> bye"]  # a line before the record, logged as it is read


@pytest.mark.parametrize(
    ("names", "kind"),
    [
        ({"sentinel"}, "sentinel"),
        ({"newline"}, "newline"),
        ({"expect_0"}, 0),
        ({"expect_3", "inner"}, 3),
        (set(), _PROMPT),
        ({"who"}, _PROMPT),
    ],
)
def test_the_kind_of_a_match_is_read_from_its_names(names, kind):
    assert _read_kind(frozenset(names)) == kind


@pytest.mark.asyncio
async def test_a_bracketed_launch_whose_prompt_spans_the_begin_line_starts():
    s = await opened_stream_session()
    s.feed(f"x\n{_begin(s)}Welcome\napp> ")
    sink: list[str] = []
    reply, _ = await _read_to_prompt(s, sink, ReplyEnd(prompt=re.compile(r"(?s).*app> \Z")))
    assert reply.began
    assert reply.record is None
    assert reply.tail == ""
    assert sink == ["Welcome"]  # nothing before BEGIN is output


@pytest.mark.asyncio
async def test_a_credential_answered_once_lets_a_later_expect_answer_its_repeat():
    s = await opened_stream_session()
    for chunk in (_begin(s), "pw: ", "\n", "pw: ", "\n", _end(s, 0)):
        s.feed(chunk)
    credential = CredentialExpect("pw: ", SecretStr("secret"), user="admin", host="box")
    reply = await _read(s, [], expects=[credential, ("pw: ", "again\n")])
    assert reply.record is not None
    assert s.shell.writes.count("secret\n") == 1
    assert s.shell.writes.count("again\n") == 1


class _UntilOverride(LocalSession):
    """A built-in transport's subclass that overrides only ``read_transport_until``."""

    def __init__(self) -> None:
        super().__init__()
        self.reads: list[str] = []

    async def read_transport_until(self, *, pattern: re.Pattern[str]) -> str:
        data = await super().read_transport_until(pattern=pattern)
        self.reads.append(data)
        return data


class _RecordingReads:
    """A mixin, placed before the transport class, that overrides only ``read_transport_until``."""

    reads: list[str]

    async def read_transport_until(self, *, pattern: re.Pattern[str]) -> str:
        data = await super().read_transport_until(pattern=pattern)  # ty: ignore[unresolved-attribute]
        self.reads.append(data)
        return data


class _MixedIn(_RecordingReads, LocalSession):
    def __init__(self) -> None:
        super().__init__()
        self.reads = []


@pytest.mark.asyncio
@pytest.mark.parametrize("cls", [_UntilOverride, _MixedIn], ids=["subclass", "mixin"])
async def test_an_override_of_read_transport_until_alone_sees_a_command_s_reads(cls):
    s = cls()
    try:
        result = await s.run_cmd(cmd="echo seen-by-the-override")
        assert result.output == "seen-by-the-override"
        assert any("seen-by-the-override" in read for read in s.reads)
    finally:
        await s.close()


async def _run_seen(s: LocalSession, word: str) -> None:
    try:
        assert (await s.run_cmd(cmd=f"echo {word}")).output == word
    finally:
        await s.close()


@pytest.mark.asyncio
async def test_a_class_level_patch_of_read_transport_until_sees_a_command_s_reads(monkeypatch):
    reads: list[str] = []
    original = LocalSession.read_transport_until

    async def spy(self, *, pattern):
        data = await original(self, pattern=pattern)
        reads.append(data)
        return data

    monkeypatch.setattr(LocalSession, "read_transport_until", spy)
    await _run_seen(LocalSession(), "seen-by-the-class-patch")
    assert any("seen-by-the-class-patch" in read for read in reads)


@pytest.mark.asyncio
async def test_an_instance_patch_of_read_transport_until_sees_a_command_s_reads(monkeypatch):
    s = LocalSession()
    reads: list[str] = []
    original = s.read_transport_until

    async def spy(*, pattern):
        data = await original(pattern=pattern)
        reads.append(data)
        return data

    monkeypatch.setattr(s, "read_transport_until", spy)
    await _run_seen(s, "seen-by-the-instance-patch")
    assert any("seen-by-the-instance-patch" in read for read in reads)


@pytest.mark.asyncio
async def test_an_unpatched_built_in_reads_through_read_transport_match(monkeypatch):
    matches: list[str] = []
    original = LocalSession.read_transport_match

    async def spy(self, *, pattern):
        matched = await original(self, pattern=pattern)
        matches.append(matched.data)
        return matched

    monkeypatch.setattr(LocalSession, "read_transport_match", spy)
    await _run_seen(LocalSession(), "seen-by-the-match")
    assert any("seen-by-the-match" in read for read in matches)


class _Neither(ShellSession):
    """A transport that implements neither read hook."""

    async def open_transport(self) -> None:
        return None

    async def write_transport(self, *, data) -> None:
        return None

    async def _take_unread(self) -> str:
        return ""

    async def close(self) -> None:
        return None


def test_a_transport_with_neither_read_hook_cannot_be_instantiated():
    with pytest.raises(TypeError, match=r"abstract.*\bread_transport_until\b"):
        _Neither()


@pytest.mark.asyncio
async def test_the_first_expect_in_list_order_answers_as_before():
    s = await opened_stream_session()
    # Letters no marker holds (its id is hex), so nothing before BEGIN matches.
    for chunk in (_begin(s), "pq", "\n", _end(s, 0)):
        s.feed(chunk)
    reply = await _read(s, [], expects=[("q", "one\n"), ("pq", "two\n")])
    assert reply.record is not None
    assert s.shell.writes.count("one\n") == 1  # list order, though "pq" matched first
    assert "two\n" not in s.shell.writes


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "chunks", [["Continue?\nmore\n"], ["Continue?\n", "more\n"]], ids=["one read", "two reads"]
)
async def test_a_dollar_anchored_expect_is_answered_once_however_the_line_arrives(chunks):
    s = await opened_stream_session()
    for chunk in (_begin(s), *chunks, _end(s, 0)):
        s.feed(chunk)
    reply = await _read(s, [], expects=[(r"Continue\?$", "y\n")])
    assert reply.record is not None
    assert s.shell.writes.count("y\n") == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("prompt", "is_prompt"), [(r"\sapp> \Z", False), (r"app> \Z", True)], ids=["\\s", "plain"]
)
@pytest.mark.parametrize(
    "chunks", [["banner\napp> "], ["banner\n", "app> "]], ids=["one read", "two reads"]
)
async def test_a_prompt_is_matched_in_the_line_in_progress_however_the_text_arrives(
    chunks, prompt, is_prompt
):
    s = await opened_stream_session()
    for chunk in chunks:
        s.feed(chunk)
    sink: list[str] = []
    if not is_prompt:
        # The line break before the prompt is never part of the line read:
        # the read waits on, and the silent fake ends it.
        with pytest.raises(asyncio.TimeoutError):
            await _read_to_prompt(s, sink, _app_end(prompt))
        assert sink == ["banner"]
        return
    reply, _ = await _read_to_prompt(s, sink, _app_end(prompt))
    assert reply.record is None
    assert reply.tail == ""
    assert sink == ["banner"]


@pytest.mark.asyncio
async def test_a_coloured_prompt_s_leading_sequence_is_not_logged_as_a_line():
    s = await opened_stream_session()
    s.feed("out\n\x1b[1mapp> \x1b[0m")
    sink: list[str] = []
    reply, _ = await _read_to_prompt(s, sink, _app_end(r"app> "))
    assert reply.record is None
    assert reply.tail == ""
    assert sink == ["out"]


# --- A caller's expect never splits otto's marker lines ---

# A session id whose hex holds letters and digits a caller's pattern may match.
_FIXED_ID = "a0a0a0a0a0a0"

_ON_EACH_SESSION = pytest.mark.parametrize("terminal", [False, True], ids=["pipe", "terminal"])


async def _fixed_session(terminal: bool) -> DialectStreamSession:
    s = await opened_stream_session(session_id=_FIXED_ID, terminal=terminal)
    assert s.markers.begin == f"__OTTO_{_FIXED_ID}_BEGIN__"
    return s


def _eol(terminal: bool) -> str:
    return "\r\n" if terminal else "\n"


def _on_answer(s: DialectStreamSession, answer: str, *chunks: str) -> None:
    """Make the console print *chunks* once *answer* is typed: a command that waits for it.

    Unanswered, the read finds nothing more and the silent fake ends it
    with :exc:`asyncio.TimeoutError`, as a real command's budget would.
    """

    async def on_write(text: str) -> None:
        if text == answer:
            for chunk in chunks:
                s.feed(chunk)

    s.on_write = on_write


@pytest.mark.asyncio
@_ON_EACH_SESSION
async def test_an_expect_matching_inside_the_begin_marker_is_still_answered(terminal):
    s = await _fixed_session(terminal)
    eol = _eol(terminal)
    s.feed(s.markers.begin + eol)
    s.feed("q-a: ")
    _on_answer(s, "zzz\n", f"got-zzz{eol}", end_record(s.markers, 0) + eol)
    reply = await _read(s, [], expects=[("a", "zzz\n")])  # no timeout
    assert reply.began
    assert reply.record is not None
    assert s.shell.writes.count("zzz\n") == 1


@pytest.mark.asyncio
@_ON_EACH_SESSION
async def test_an_expect_matching_the_fixed_part_of_a_marker_is_still_answered(terminal):
    s = await _fixed_session(terminal)
    eol = _eol(terminal)
    s.feed(s.markers.begin + eol)
    s.feed("q-N: ")
    _on_answer(s, "y\n", f"done{eol}", end_record(s.markers, 0) + eol)
    # Unescaped: a class that matches the N of BEGIN (and of END).
    reply = await _read(s, [], expects=[("[y/N]", "y\n")])  # no timeout
    assert reply.began
    assert reply.record is not None
    assert s.shell.writes.count("y\n") == 1


class _Staged(deque):
    """The chunks of a stream that delivers *late* only once the rest is read.

    When the read first finds it empty, the answers typed so far (the
    writes equal to *answer*) are recorded in :attr:`before_late`.
    """

    def __init__(self, s: DialectStreamSession, late: list[str], answer: str) -> None:
        super().__init__()
        self._s, self._late, self._answer = s, late, answer
        self.before_late: int | None = None

    def __bool__(self) -> bool:
        if not len(self) and self._late:
            self.before_late = self._s.shell.writes.count(self._answer)
            self.extend(self._late)
            self._late = []
        return len(self) > 0


async def _read_finished(
    s: DialectStreamSession, chunks: list[str], expects=None
) -> tuple[Reply, list[str]]:
    """Read *chunks* as one command's reply, its log finished; return the reply and the log."""
    for chunk in chunks:
        s.feed(chunk)
    sink: list[str] = []
    line_log = s._line_log(sink.append)
    reply = await s._read_reply(
        PAYLOAD, ReplyEnd(), expects=expects, read=ExecOutput(), line_log=line_log
    )
    buffer = s._undo_terminal_mapping(reply.read.raw())
    output = s._frame.parse_output(buffer, cmd="x", m=s.markers)
    s._log_rest(line_log, sink.append, ended=reply.final_lines, tail=reply.tail, value=output)
    return reply, sink


@pytest.mark.asyncio
@_ON_EACH_SESSION
@pytest.mark.parametrize(
    ("split", "pattern"),
    [
        (split, pattern)
        for split in ("begin line", "end record")
        for pattern in ("a", "_", "E", r"\d")
        # An END record against "_" is the one residual, pinned on its own below.
        if (split, pattern) != ("end record", "_")
    ],
)
async def test_no_answer_is_written_for_text_inside_a_marker(split, pattern, terminal):
    eol = _eol(terminal)
    plain = await _fixed_session(terminal)
    begin, out, record = plain.markers.begin + eol, f"out{eol}", end_record(plain.markers, 3) + eol
    want, want_log = await _read_finished(plain, [begin, out, record])
    cut_in = begin if split == "begin line" else record
    for cut in range(1, len(cut_in)):
        s = await _fixed_session(terminal)
        halves = [cut_in[:cut], cut_in[cut:]]
        if split == "begin line":
            # The record arrives only once the BEGIN line and "out" are read,
            # so the answers before it are counted on their own.
            s._chunks = staged = _Staged(s, [record], "zzz\n")
            chunks = [*halves, out]
        else:
            staged, chunks = None, [begin, out, *halves]
        reply, log = await _read_finished(s, chunks, expects=[(pattern, "zzz\n")])
        if staged is not None:
            # Nothing of the BEGIN line is ever answered, for every pattern.
            assert staged.before_late == 0, cut
        # Nor the END record: whole after a cut BEGIN line, where the record
        # wins over an expect at its start (#1682); cut itself, these patterns
        # match only inside marker text, which is never offered.
        assert "zzz\n" not in s.shell.writes, cut
        assert reply.began, cut
        assert reply.record is not None, cut
        buffer = s._undo_terminal_mapping(reply.read.raw())
        assert s._frame.extract_retcode(buffer, m=s.markers) == 3, cut
        assert (reply.final_lines, reply.tail, log) == (want.final_lines, want.tail, want_log), cut


@pytest.mark.asyncio
@_ON_EACH_SESSION
@pytest.mark.parametrize(
    ("text", "pattern", "answers"),
    [("sure? ", r"sure\? ", 1), ("sure__O", "sure__O", 0)],
    ids=["question", "ends like a marker"],
)
async def test_an_expect_on_the_text_before_the_end_record_on_one_line_is_answered(
    text, pattern, answers, terminal
):
    # A question is answered as its text arrives, before the record. Text
    # held back as a marker that might be arriving, which the END record then
    # follows, is never answered: the command has ended, and the shell would
    # read the answer as a command.
    s = await _fixed_session(terminal)
    s.feed(s.markers.begin + _eol(terminal))
    # No line end after the output: the END record follows it on its line.
    s.feed(text + end_record(s.markers, 0) + _eol(terminal))
    reply = await _read(s, [], expects=[(pattern, "y\n")])
    assert reply.record is not None
    assert reply.tail == text
    assert s.shell.writes.count("y\n") == answers
    buffer = s._undo_terminal_mapping(reply.read.raw())
    assert s._frame.extract_retcode(buffer, m=s.markers) == 0
    assert s._frame.parse_output(buffer, cmd="x", m=s.markers) == text


@pytest.mark.asyncio
@_ON_EACH_SESSION
async def test_a_marker_cut_after_its_first_underscores_is_the_one_residual(terminal):
    # An END record that arrives cut, wherever it was split, cannot match the
    # read's pattern yet, so an expect matching "_" ends a read at its first
    # and second characters: those two are too short to be told from a
    # question ending in "__" and are answered (#1682). The rest of the record
    # is never answered, and the record and its return code are still read.
    # A record that arrives whole is never answered (the test below).
    eol = _eol(terminal)
    probe = await _fixed_session(terminal)
    record = end_record(probe.markers, 3) + eol
    for cut in range(1, len(record)):
        s = await _fixed_session(terminal)
        for chunk in (probe.markers.begin + eol, f"out{eol}", record[:cut], record[cut:]):
            s.feed(chunk)
        reply = await _read(s, [], expects=[("_", "zzz\n")])
        # Cut after its last character (only its line end left), it was whole.
        cut_inside = s._end_match_in(record[:cut]) is None
        assert s.shell.writes.count("zzz\n") == (2 if cut_inside else 0), cut
        assert reply.began, cut
        assert reply.record is not None, cut
        buffer = s._undo_terminal_mapping(reply.read.raw())
        assert s._frame.extract_retcode(buffer, m=s.markers) == 3, cut
        assert reply.tail == "", cut


@pytest.mark.asyncio
@_ON_EACH_SESSION
@pytest.mark.parametrize("pattern", ["_", "__", "[_-]", "_+"])
@pytest.mark.parametrize("same_chunk", [False, True], ids=["own-chunk", "after-the-output"])
async def test_an_end_record_that_arrives_whole_is_never_answered(pattern, same_chunk, terminal):
    # #1682: the read's pattern looks for the END record before the caller's
    # patterns, so where both match at the record's start, the record wins.
    eol = _eol(terminal)
    s = await _fixed_session(terminal)
    record = end_record(s.markers, 3) + eol
    chunks = [f"out{eol}" + record] if same_chunk else [f"out{eol}", record]
    for chunk in (s.markers.begin + eol, *chunks):
        s.feed(chunk)
    reply = await _read(s, [], expects=[(pattern, "zzz\n")])
    assert "zzz\n" not in s.shell.writes
    assert reply.record is not None
    buffer = s._undo_terminal_mapping(reply.read.raw())
    assert s._frame.extract_retcode(buffer, m=s.markers) == 3
    assert s._frame.parse_output(buffer, cmd="x", m=s.markers) == "out"


@pytest.mark.asyncio
@_ON_EACH_SESSION
@pytest.mark.parametrize("question", ["name_", "name__"])
async def test_a_question_ending_in_an_underscore_is_answered_at_once(question, terminal):
    s = await _fixed_session(terminal)
    eol = _eol(terminal)
    s.feed(s.markers.begin + eol)
    s.feed(question)
    # The answer differs from the typed line (PAYLOAD), so only the answer feeds the rest.
    _on_answer(s, "nm\n", eol, end_record(s.markers, 0) + eol)
    reply = await _read(s, [], expects=[("name_", "nm\n")])  # no timeout
    assert reply.record is not None
    assert s.shell.writes.count("nm\n") == 1


@pytest.mark.asyncio
@_ON_EACH_SESSION
async def test_a_lookahead_expect_is_answered_on_a_piece_that_also_holds_the_begin_line(
    monkeypatch, terminal
):
    # A transport whose read hands the BEGIN line and the question back as one
    # piece, ended by the expect: the lookahead's match is all in the text
    # offered, so the expect that ended the read answers, though a search of
    # that text alone (which lacks " more") finds no match.
    s = await _fixed_session(terminal)
    eol = _eol(terminal)
    head = s.markers.begin + eol
    rest = f" more{eol}"
    record = end_record(s.markers, 0)
    reads = [
        ReadMatch(data=f"{head}ask", start=len(head), names=frozenset({"expect_0"})),
        ReadMatch(data=rest, start=len(rest) - 1, names=frozenset({"newline"})),
        ReadMatch(data=record, start=0, names=frozenset({"sentinel"})),
    ]

    async def read_transport_match(*, pattern):
        if not reads:
            raise asyncio.TimeoutError("nothing scripted")
        return reads.pop(0)

    monkeypatch.setattr(s, "read_transport_match", read_transport_match)
    reply = await _read(s, [], expects=[("ask(?= more)", "y\n")])
    assert reply.began
    assert reply.record is not None
    assert s.shell.writes.count("y\n") == 1


@pytest.mark.asyncio
async def test_a_run_cancelled_while_its_timeout_takes_the_unread_text_is_stopped_at_once(
    monkeypatch,
):
    """A cancel landing in the timed-out run's take gets the stop a cancel gets, never deferred."""
    from tests.unit.host._sessions import confirms_fail_fast

    confirms_fail_fast(monkeypatch)
    s = await opened_stream_session()
    held = asyncio.Event()

    async def take_unread() -> str:
        held.set()
        await asyncio.Event().wait()
        return ""

    # The shell answers nothing: the run's read times out at once.
    s.shell._blocked = True
    monkeypatch.setattr(s, "_take_unread", take_unread)
    task = asyncio.ensure_future(s.run_cmd(cmd="echo x", timeout=5.0))
    await held.wait()
    before = len(s.shell.writes)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    # Stopped before the cancel returned: the interrupt was written then.
    assert "\x03" in s.shell.writes[before:]
