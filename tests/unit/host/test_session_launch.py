"""The shared bounded body every command entry runs through."""

import asyncio
import logging
import re
from unittest.mock import AsyncMock

import pytest

from otto.host import app_shell as app_shell_mod
from otto.host import session as session_mod
from otto.host.command_frame import (
    BashFrame,
    RawFrame,
    ZephyrFrame,
    _launch_is_bracketed,
    begin_line_ending,
)
from otto.host.errors import UntypableCommandError
from otto.host.host import _validate_timeout
from otto.host.output_codec import is_bounded
from otto.host.session import (
    AppLeave,
    AppReply,
    CommandResult,
    DeclinedSession,
    ExecOutput,
    LaunchStarted,
    ReplyEnd,
    identity_fold,
)
from otto.logger.mode import LogMode
from otto.result import CommandNotRunError
from otto.utils import Status
from tests._fixtures.dialect_shell import (
    DialectShell,
    DialectStreamSession,
    opened_stream_session,
)
from tests._fixtures.fake_shell import end_record, parse_bash_frame
from tests.conftest import active_context
from tests.unit.host._sessions import Unbracketed, app_session, confirms_fail_fast


def _dead_unless(dies: bool) -> str:
    """What a timed-out result adds when its stop never got an answer (#1905).

    An application that dies on the interrupt hands back the shell, which
    answers; one that survives it never does, under ``confirms_fail_fast``'s
    0.01 s recovery deadline, and the result says the session is dead.
    """
    return (
        ""
        if dies
        else "; the shell did not answer otto's interrupt within 0.01s: its session is dead"
    )


async def _never(_sink, _output, _line_log) -> CommandResult:
    await asyncio.Event().wait()
    raise AssertionError("unreachable")


def _unexpected_lost(exc: BaseException) -> CommandResult:
    raise AssertionError(f"lost called with {exc!r}")


@pytest.mark.asyncio
async def test_the_shared_body_stops_a_step_that_outlives_its_timeout():
    s = await opened_stream_session()
    r = await s._run_bounded(
        _never, cmd="c", timeout=0.05, on_output=None, lost=lambda exc: s._lost_result("c", exc)
    )
    assert (r.timed_out, r.output) == (True, "Command timed out after 0.05s")
    assert "\x03" in s.shell.writes  # the stop ran
    assert s.alive  # and confirmed the shell
    assert not s._needs_recovery


@pytest.mark.asyncio
async def test_the_shared_body_recovers_a_flagged_session_before_its_step_runs():
    s = await opened_stream_session()
    s._needs_recovery = True
    seen: list[bool] = []

    async def step(_sink, _output, _line_log) -> CommandResult:
        seen.append(s._needs_recovery)
        return CommandResult(status=Status.Success, output="", command="c", retcode=0)

    await s._run_bounded(
        step, cmd="c", timeout=5, on_output=None, lost=lambda exc: s._lost_result("c", exc)
    )
    assert seen == [False]


@pytest.mark.asyncio
async def test_the_shared_body_refuses_a_dead_session_before_its_step_runs():
    s = await opened_stream_session()
    s._alive = False
    called: list[bool] = []

    async def step(_sink, _output, _line_log) -> CommandResult:
        called.append(True)
        raise AssertionError("unreachable")

    with pytest.raises(RuntimeError, match="not alive"):
        await s._run_bounded(step, cmd="c", timeout=5, on_output=None, lost=_unexpected_lost)
    assert called == []


@pytest.mark.asyncio
async def test_a_transport_lost_while_getting_ready_is_not_turned_into_a_result(monkeypatch):
    s = await opened_stream_session()

    async def ready() -> None:
        raise ConnectionResetError

    monkeypatch.setattr(s, "_ensure_ready", ready)
    with pytest.raises(ConnectionResetError):
        await s._run_bounded(_never, cmd="c", timeout=5, on_output=None, lost=_unexpected_lost)


@pytest.mark.asyncio
async def test_a_transport_lost_inside_the_step_goes_to_the_lost_handler():
    s = await opened_stream_session()
    sentinel = CommandResult(status=Status.Error, output="lost", command="c", retcode=-1)

    async def step(_sink, _output, _line_log) -> CommandResult:
        raise asyncio.IncompleteReadError(b"", None)

    r = await s._run_bounded(step, cmd="c", timeout=5, on_output=None, lost=lambda exc: sentinel)
    assert r is sentinel


# --- The launch step ---

PROMPT = re.compile(r"mysql> \Z")


async def _launch_session(*, session_kw=None, **shell_kw) -> DialectStreamSession:
    shell = {"app_launch": "mysql\n", "app_prompt": "mysql> ", "app_greets": False} | shell_kw
    return await opened_stream_session(DialectShell(**shell), **(session_kw or {}))


def _b(s) -> str:
    return f"{s.markers.begin}\r\n"


def _started_after_fed_begin(s) -> LaunchStarted:
    """The start a bracketed launch reports after ``_b(s)``: its BEGIN line's ending, folded."""
    folded = s._undo_terminal_mapping(_b(s))
    return LaunchStarted(begin_line_ending(folded, len(s.markers.begin)))


def _started_bare(s) -> LaunchStarted:
    """The start a bare launch reports: the ending the session's terminal mapping leaves."""
    return LaunchStarted(s._line_ending_of(None))


def _end(s, code: int) -> str:
    return end_record(s.markers, code) + "\r\n"


async def _launch(s, started, logged=None):
    return await s._launch_cmd(
        cmd="mysql",
        framed=_launch_is_bracketed(type(s._frame)),
        started=re.compile(started) if isinstance(started, str) else started,
        timeout=5.0,
        on_output=logged.append if logged is not None else None,
    )


def _interrupted_after_the_frame(s) -> bool:
    writes = s.shell.writes
    framed = next(i for i, w in enumerate(writes) if s.markers.begin in w)
    return "\x03" in writes[framed + 1 :]


async def _assert_health(s, *, dies: bool) -> None:
    if dies:
        assert s.alive
        assert not s._needs_recovery
        assert (await s.run_cmd(cmd="x")).output == "bash:x"
    else:
        assert not s.alive
        with pytest.raises(RuntimeError, match="not alive"):
            await s.run_cmd(cmd="x")


@pytest.mark.asyncio
async def test_text_before_begin_is_never_taken_for_the_prompt():
    s = await _launch_session()
    logged: list[str] = []
    for chunk in ("vagrant@fake:~$ > ", _b(s), "Welcome\r\n> "):
        s.feed(chunk)
    assert await _launch(s, r"> ", logged) == _started_after_fed_begin(s)
    assert logged == ["Welcome"]
    assert s._reader.unmatched == ""


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("prompt", "text"), [(r"(\w+)-\1> ", "ab-ab> "), (r"(?P<who>mysql)> \Z", "mysql> ")]
)
async def test_a_prompt_keeps_its_own_numbered_and_named_groups(prompt, text):
    s = await _launch_session()
    s.feed(_b(s) + text)
    assert await _launch(s, prompt) == _started_after_fed_begin(s)


@pytest.mark.asyncio
async def test_what_arrives_after_the_prompt_stays_unread():
    s = await _launch_session()
    s.feed(_b(s) + "app> early")
    assert await _launch(s, r"app> ") == _started_after_fed_begin(s)
    assert s._reader.unmatched == "early"


@pytest.mark.asyncio
async def test_a_launch_that_ends_first_returns_its_status_and_output():
    s = await _launch_session()
    s.feed(_b(s) + "bash: mysql: command not found\r\n" + _end(s, 127))
    r = await _launch(s, PROMPT)
    assert (r.retcode, r.output, r.timed_out) == (127, "bash: mysql: command not found", False)
    assert s.alive
    assert not s._needs_recovery
    assert "\x03" not in s.shell.writes


@pytest.mark.asyncio
async def test_a_launch_that_ends_with_status_zero_is_reported_the_same_way():
    s = await _launch_session()
    s.feed(_b(s) + _end(s, 0))
    r = await _launch(s, PROMPT)
    assert (r.retcode, r.output) == (0, "")


@pytest.mark.asyncio
async def test_a_read_that_holds_the_prompt_and_the_end_record_has_ended():
    s = await _launch_session()
    s.feed(_b(s) + "mysql> bye\r\n" + _end(s, 0))
    r = await _launch(s, r"(?s)mysql> .*")
    assert r.retcode == 0


@pytest.mark.asyncio
async def test_an_unanchored_prompt_before_the_end_record_has_started():
    s = await _launch_session()
    s.feed(_b(s) + "mysql> " + _end(s, 0))
    assert await _launch(s, r"mysql> ") == _started_after_fed_begin(s)
    assert s._reader.unmatched == _end(s, 0)


@pytest.mark.asyncio
async def test_the_started_path_logs_the_banner_lines_and_not_the_prompt():
    s = await _launch_session()
    logged: list[str] = []
    s.feed(_b(s) + "Welcome\r\nType help.\r\nmysql> ")
    assert await _launch(s, PROMPT, logged) == _started_after_fed_begin(s)
    assert logged == ["Welcome", "Type help."]


@pytest.mark.asyncio
async def test_an_end_record_with_no_begin_is_stopped_not_reported_as_ended(monkeypatch):
    confirms_fail_fast(monkeypatch)
    s = await _launch_session()
    s.feed(_end(s, 0))
    r = await _launch(s, PROMPT)
    assert r.timed_out
    assert "\x03" in s.shell.writes
    assert not s.alive


@pytest.mark.asyncio
@pytest.mark.parametrize("dies", [True, False], ids=["dies", "survives"])
async def test_a_launch_that_neither_prompts_nor_ends_is_stopped_at_once(dies, monkeypatch):
    if not dies:
        confirms_fail_fast(monkeypatch)
    s = await _launch_session(app_dies_on_interrupt=dies)
    s.feed(_b(s) + "Welcome\r\nwrong> ")
    r = await _launch(s, PROMPT)
    assert r.output == f"Command timed out after 5.0s{_dead_unless(dies)}\nWelcome\nwrong> "
    assert _interrupted_after_the_frame(s)
    await _assert_health(s, dies=dies)


@pytest.mark.asyncio
async def test_a_lost_transport_raises_its_own_error_and_marks_the_session_dead():
    s = await _launch_session()
    s.feed(_b(s))
    s.lose_transport()
    with pytest.raises(asyncio.IncompleteReadError):
        await _launch(s, PROMPT)
    assert not s.alive


@pytest.mark.asyncio
async def test_a_frame_that_cannot_bracket_types_the_bare_line():
    s = await _launch_session(
        session_kw={"command_frame": Unbracketed()}, app_greets=True, app_banner="hi\n"
    )
    logged: list[str] = []
    assert await _launch(s, PROMPT, logged) == _started_bare(s)
    assert s.shell.writes[-1] == "mysql\n"
    assert logged == ["hi"]


@pytest.mark.asyncio
async def test_a_frame_that_never_set_the_attribute_types_the_bare_line_and_logs_as_expect_did():
    s = await _launch_session(app_greets=True, app_banner="\x1b[1;31mhi\x1b[m\n")
    await s.send("python3\n")
    await s.enter_frame(frame=ZephyrFrame())
    logged: list[str] = []
    assert await _launch(s, PROMPT, logged) == _started_bare(s)
    assert s.shell.writes[-1] == "mysql\n"
    assert logged[-1:] == ["\x1b[1;31mhi\x1b[m"]


@pytest.mark.asyncio
@pytest.mark.parametrize("dies", [True, False], ids=["dies", "survives"])
async def test_a_bare_launch_that_times_out_reports_the_raw_read_and_is_stopped(dies, monkeypatch):
    if not dies:
        confirms_fail_fast(monkeypatch)
    s = await _launch_session(
        session_kw={"command_frame": Unbracketed()},
        app_greets=True,
        app_prompt="wrong> ",
        app_dies_on_interrupt=dies,
    )
    r = await _launch(s, PROMPT)
    assert r.output == f"Command timed out after 5.0s{_dead_unless(dies)}\nwrong> "
    assert "\x03" in s.shell.writes
    await _assert_health(s, dies=dies)


@pytest.mark.asyncio
async def test_a_raw_landing_types_the_bare_line_and_a_timeout_writes_nothing_more():
    # The fake answers a bare launch line with its prompt whatever app_greets
    # says, so the prompt it prints is one the launch does not wait for.
    s = await _launch_session(session_kw={"command_frame": RawFrame()}, app_prompt="wrong> ")
    r = await _launch(s, PROMPT)
    assert s.shell.writes == ["mysql\n"]
    assert r.timed_out
    assert not s.alive


@pytest.mark.asyncio
async def test_the_frame_entered_decides_not_the_frame_the_session_landed_in():
    s = await _launch_session(session_kw={"command_frame": Unbracketed()}, app_greets=True)
    await s.enter_frame(frame=BashFrame())
    await _launch(s, PROMPT)
    framed = parse_bash_frame(s.shell.writes[-1])
    assert framed is not None
    assert framed.cmd == "mysql"


@pytest.mark.asyncio
async def test_on_a_pipe_the_launch_is_typed_as_one_quoted_word():
    s = await _launch_session(session_kw={"terminal": False}, app_greets=True)
    # The fake ends its own BEGIN line in "\n", which no mapping changes.
    assert await _launch(s, PROMPT) == LaunchStarted("\n")
    assert s.shell.writes[-1] == BashFrame().frame("\\eval 'mysql'", m=s.markers)


@pytest.mark.asyncio
async def test_a_launch_cancelled_while_its_frame_is_written_is_stopped():
    s = await _launch_session()
    writing = asyncio.Event()

    async def on_write(text: str) -> None:
        if s.markers.begin in text:
            writing.set()
            await asyncio.Event().wait()

    s.on_write = on_write
    task = asyncio.ensure_future(_launch(s, PROMPT))
    await writing.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert "\x03" in s.shell.writes
    assert s.alive
    assert not s._needs_recovery
    assert s.shell.mode == "bash"


@pytest.mark.asyncio
@pytest.mark.parametrize("dies", [True, False], ids=["dies", "survives"])
async def test_a_launch_cancelled_while_it_reads_is_stopped(dies, monkeypatch):
    if not dies:
        confirms_fail_fast(monkeypatch)
    s = await _launch_session(app_dies_on_interrupt=dies)
    s.block_when_silent = True
    task = asyncio.ensure_future(_launch(s, PROMPT))
    await s.blocked.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert "\x03" in s.shell.writes
    if dies:
        assert s.alive
        assert not s._needs_recovery
    else:
        assert not s.alive


@pytest.mark.asyncio
@pytest.mark.parametrize("bare", [False, True], ids=["framed", "bare"])
async def test_a_sink_that_raises_on_a_started_launch_s_text_leaves_the_session_flagged(bare):
    kw = {"command_frame": Unbracketed()} if bare else {}
    s = await _launch_session(
        session_kw=kw, app_greets=True, app_banner="Welcome\n", app_dies_on_interrupt=True
    )

    def sink(line: str) -> None:
        if line == "Welcome":
            raise ValueError("sink")

    with pytest.raises(ValueError, match="sink"):
        await s._launch_cmd(
            cmd="mysql",
            started=PROMPT,
            framed=_launch_is_bracketed(type(s._frame)),
            timeout=5.0,
            on_output=sink,
        )
    assert s._needs_recovery
    assert s.alive
    assert (await s.run_cmd(cmd="x")).output == "bash:x"
    assert (await s.run_cmd(cmd="y")).output == "bash:y"


class _RaisesOnLaunchStarted(logging.Handler):
    """A handler whose ``emit`` raises on the launch's ``launch started`` debug record."""

    def emit(self, record: logging.LogRecord) -> None:
        if "launch started" in record.getMessage():
            raise ValueError("handler")


@pytest.mark.asyncio
async def test_a_handler_that_raises_on_the_launch_started_record_leaves_the_session_flagged():
    s = await _launch_session(app_greets=True, app_dies_on_interrupt=True)
    handler = _RaisesOnLaunchStarted(logging.DEBUG)
    level = session_mod.logger.level
    session_mod.logger.addHandler(handler)
    session_mod.logger.setLevel(logging.DEBUG)
    try:
        with pytest.raises(ValueError, match="handler"):
            await _launch(s, PROMPT)
    finally:
        session_mod.logger.removeHandler(handler)
        session_mod.logger.setLevel(level)
    assert s._needs_recovery
    assert s.alive
    assert (await s.run_cmd(cmd="x")).output == "bash:x"
    assert (await s.run_cmd(cmd="y")).output == "bash:y"


@pytest.mark.asyncio
async def test_a_started_launch_leaves_the_session_unflagged_when_its_log_is_delivered():
    s = await _launch_session(app_greets=True)
    # The fake ends its own BEGIN line in "\n", which no mapping changes.
    assert await _launch(s, PROMPT) == LaunchStarted("\n")
    assert not s._needs_recovery


@pytest.mark.asyncio
async def test_the_end_record_helper_splits_raw_text_and_ignores_a_literal_dollar_question():
    s = await opened_stream_session()
    text = "a\r\n" + end_record(s.markers, 3)
    match = s._end_match_in(text)
    assert match is not None
    assert text[: match.start()] == "a\r\n"
    assert s._end_record_status(text) == 3
    assert s._end_match_in(f"{s.markers.end_prefix}$?__") is None
    assert s._end_match_in("mysql> ") is None


class _WholeBufferStatus(BashFrame):
    """A custom frame whose status reader refuses a text that lacks its BEGIN line."""

    type_name = "whole-buffer-status"

    def extract_retcode(self, buffer, *, m):
        if m.begin not in buffer:
            raise ValueError("extract_retcode called on a chunk")
        return super().extract_retcode(buffer, m=m)


@pytest.mark.asyncio
async def test_a_run_reads_its_status_from_the_whole_buffer_only():
    s = await opened_stream_session(command_frame=_WholeBufferStatus())
    r = await s.run_cmd(cmd="x")
    assert (r.output, r.retcode) == ("bash:x", 0)


@pytest.mark.asyncio
async def test_the_launch_pattern_returns_at_every_line_end_and_is_not_bounded():
    s = await opened_stream_session()
    p = s._build_combined_pattern(None, ReplyEnd(prompt=re.compile("(a)\\1", re.IGNORECASE)))
    m = p.match("AA")
    assert m is not None
    assert m.group(1) == "A"
    newline = p.search("x\n")
    assert newline is not None
    assert newline.lastgroup == "newline"
    record = p.search(end_record(s.markers, 3))
    assert record is not None
    assert record.lastgroup == "sentinel"
    assert not is_bounded(p)
    assert set(p.groupindex) == {"sentinel", "newline"}
    bare = s._build_combined_pattern(
        None, ReplyEnd(record=False, prompt=re.compile("(a)\\1"), gated=False)
    )
    assert set(bare.groupindex) == {"newline"}
    assert not is_bounded(bare)


def _declined_session(commands: list[tuple[str, LogMode]]) -> DeclinedSession:
    return DeclinedSession(
        name="app",
        log_command=lambda text, mode: commands.append((text, mode)),
        log_output=lambda _t, _m: None,
        fold_log=identity_fold,
        host_id="h1",
    )


@pytest.mark.asyncio
async def test_the_launch_logs_its_bare_command_and_no_marker():
    session, inner, commands, outputs = await app_session(
        DialectShell(app_launch="mysql\n", app_prompt="mysql> ", app_banner="Welcome\n")
    )
    assert await session._launch(
        "mysql", started=PROMPT, framed=True, timeout=5.0
    ) == LaunchStarted("\n")
    assert commands == [("mysql", LogMode.NORMAL)]
    assert outputs == [("Welcome", LogMode.NORMAL)]
    assert "__OTTO_" not in repr(commands + outputs)
    assert parse_bash_frame(inner.shell.writes[-1]).cmd == "mysql"  # the bytes are the frame's


@pytest.mark.asyncio
async def test_the_launch_logs_under_the_session_s_folded_mode():
    session, _inner, commands, _outputs = await app_session(fold_log=lambda _m: LogMode.QUIET)
    await session._launch("mysql", started=PROMPT, framed=True, timeout=5.0)
    assert commands == [("mysql", LogMode.QUIET)]


@pytest.mark.asyncio
async def test_a_launch_the_terminal_would_act_on_is_refused_before_anything_is_typed():
    session, inner, commands, _outputs = await app_session()
    writes = list(inner.shell.writes)
    with pytest.raises(UntypableCommandError):
        await session._launch("my\x03sql", started=PROMPT, framed=True, timeout=5.0)
    assert inner.shell.writes == writes
    assert commands == []


@pytest.mark.asyncio
async def test_under_a_dry_run_the_bare_launch_is_announced_and_nothing_is_typed_or_read():
    session, inner, commands, _outputs = await app_session()
    writes = list(inner.shell.writes)
    with (
        active_context(dry_run=True),
        pytest.raises(CommandNotRunError, match="preview is a PREFIX"),
    ):
        await session._launch("mysql", started=PROMPT, framed=True, timeout=5.0)
    assert commands[0] == ("[DRY RUN] send('mysql\\n')", LogMode.NORMAL)
    assert inner.shell.writes == writes


@pytest.mark.asyncio
async def test_a_declined_session_announces_the_launch_and_refuses_its_match():
    commands: list[tuple[str, LogMode]] = []
    with pytest.raises(CommandNotRunError, match="preview is a PREFIX"):
        await _declined_session(commands)._launch("mysql", started=PROMPT, framed=True, timeout=5.0)
    assert commands[0] == ("[DRY RUN] send('mysql\\n')", LogMode.NORMAL)


@pytest.mark.asyncio
async def test_an_invalid_timeout_is_refused_the_same_way_live_dry_and_declined():
    with pytest.raises(ValueError, match="NaN") as expected:
        _validate_timeout(float("nan"))
    session, inner, commands, _outputs = await app_session()
    writes = list(inner.shell.writes)
    declined: list[tuple[str, LogMode]] = []
    with pytest.raises(type(expected.value), match=re.escape(str(expected.value))):
        await session._launch("mysql", started=PROMPT, framed=True, timeout=float("nan"))
    with (
        active_context(dry_run=True),
        pytest.raises(type(expected.value), match=re.escape(str(expected.value))),
    ):
        await session._launch("mysql", started=PROMPT, framed=True, timeout=float("nan"))
    with pytest.raises(type(expected.value), match=re.escape(str(expected.value))):
        await _declined_session(declined)._launch(
            "mysql", started=PROMPT, framed=True, timeout=float("nan")
        )
    assert commands == []
    assert declined == []
    assert inner.shell.writes == writes


@pytest.mark.asyncio
async def test_leave_app_sets_the_flag_before_it_announces_or_writes_and_clears_it_when_confirmed():
    s = await _launch_session()
    seen: list[bool] = []

    async def on_write(_text: str) -> None:
        seen.append(s._needs_recovery)

    s.on_write = on_write
    await s._leave_app(
        typing="quit\n",
        deadline=app_shell_mod._EXIT_RECOVERY_TIMEOUT,
        announce=lambda: seen.append(s._needs_recovery),
    )
    assert seen
    assert all(seen)
    assert s.alive
    assert not s._needs_recovery


@pytest.mark.asyncio
async def test_leave_app_does_not_interrupt_the_app_before_the_quit_line():
    s = await _launch_session()
    s._needs_recovery = True
    before = len(s.shell.writes)
    await s._leave_app(typing="quit\n", deadline=app_shell_mod._EXIT_RECOVERY_TIMEOUT)
    assert s.shell.writes[before] == "quit\n"
    assert "\x03" not in s.shell.writes[before:]


# --- an application line's read: the prompt, or the END record of an application that exited ---


@pytest.mark.asyncio
async def test_plain_expect_is_unchanged_and_never_ends_on_the_record():
    s = await _launch_session()
    s.feed(_end(s, 0) + "mysql> ")
    assert await s.expect(PROMPT) == _end(s, 0) + "mysql> "


async def _app_read(s, prompt, payload: str = "x\n"):
    """Read an application line's reply as ``_app_cmd`` reads it: to the prompt or the record."""
    pattern = re.compile(prompt) if isinstance(prompt, str) else prompt
    return await s._read_reply(
        payload,
        ReplyEnd(prompt=pattern, gated=False),
        expects=None,
        read=ExecOutput(),
        line_log=s._line_log(lambda _line: None, begun=True, clean=False),
    )


@pytest.mark.asyncio
async def test_the_prompt_first_is_the_text_expect_returns():
    s = await _launch_session(app_greets=True, app_replies={"SELECT 1\n": "SELECT 1\n1\n"})
    await _launch(s, PROMPT)
    reply = await _app_read(s, PROMPT, "SELECT 1\n")
    assert reply.record is None
    assert reply.read.raw() == "SELECT 1\n1\nmysql> "
    assert reply.tail == ""
    assert s._reader.unmatched == ""


@pytest.mark.asyncio
async def test_the_end_record_first_gives_the_raw_text_before_it_and_the_status():
    s = await _launch_session()
    # Unfinished before the record, so the record's read carries it: a
    # complete line would be read, and logged, before the record.
    s.feed("closing" + _end(s, 3))
    reply = await _app_read(s, PROMPT)
    assert reply.record is not None
    assert reply.final_lines == []
    assert reply.tail == "closing"
    assert reply.body == "closing"
    assert s._end_record_status(reply.read.raw()) == 3
    assert s._reader.unmatched == "\r\n"


@pytest.mark.asyncio
async def test_a_read_holding_the_prompt_and_the_end_record_has_ended_on_expect():
    s = await _launch_session()
    s.feed("mysql> bye\r\n" + _end(s, 0))
    reply = await _app_read(s, r"(?s)mysql> .*")
    assert reply.record is not None
    assert s._end_record_status(reply.read.raw()) == 0


@pytest.mark.asyncio
async def test_an_unanchored_prompt_then_the_record_in_one_chunk_returns_the_prompt():
    s = await _launch_session()
    s.feed("mysql> " + _end(s, 0))
    reply = await _app_read(s, r"mysql> ")
    assert reply.record is None
    assert reply.tail == ""
    assert s._reader.unmatched == _end(s, 0)


async def _app_cmd(s) -> AppReply:
    return await s._app_cmd(
        text="x", prompt=PROMPT, bracketed=True, expects=None, timeout=5.0, ended=lambda _s: None
    )


@pytest.mark.asyncio
@pytest.mark.timeout(5)
async def test_neither_prompt_nor_end_times_out_dead_and_cancelled_as_expect_does():
    s = await _launch_session()
    with pytest.raises(asyncio.TimeoutError):
        await _app_cmd(s)
    lost = await _launch_session()
    lost.lose_transport()
    with pytest.raises(asyncio.IncompleteReadError):
        await _app_cmd(lost)
    assert not lost.alive
    held = await _launch_session()
    held.block_when_silent = True
    task = asyncio.ensure_future(_app_cmd(held))
    # The first read that waits is the look at what is pending; the cancel
    # lands in the read that follows the line.
    while "x\n" not in held.shell.writes:
        await held.blocked.wait()
        held.blocked.clear()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert held._needs_recovery
    assert held._line_started


async def _handle_app_cmd(session, statuses: list[int], *, timeout: float = 5.0):
    return await session._app_cmd(
        "crash",
        prompt=PROMPT,
        bracketed=True,
        expects=None,
        timeout=timeout,
        log=LogMode.NORMAL,
        ended=statuses.append,
    )


@pytest.mark.asyncio
async def test_the_handle_logs_the_text_before_the_record_once_and_never_the_record():
    session, inner, _commands, outputs = await app_session()
    statuses: list[int] = []
    # The app wrote CRLF and the terminal's onlcr added a CR.
    inner.feed("closing\r\r\n" + end_record(inner.markers, 3) + "\r\n")
    got = await _handle_app_cmd(session, statuses)
    assert got == AppReply(text="closing\r\r\n", status=3)
    assert statuses == [3]
    assert outputs[-1] == ("closing\r", LogMode.NORMAL)
    assert [text for text, _mode in outputs].count("closing\r") == 1
    assert session._unmapped("closing\r\r\n") == "closing\r\n"
    assert not any("__OTTO_" in text for text, _mode in outputs)


@pytest.mark.asyncio
async def test_the_handle_reports_the_status_before_it_logs():
    statuses: list[int] = []

    def raising(_text: str, _mode: LogMode) -> None:
        raise ValueError("sink")

    session, inner, _commands, _outputs = await app_session()
    session._log_output = raising
    # The text before the record is unfinished, so it is logged after the
    # record is read: a line ended before it would be logged as it arrived.
    inner.feed("closing" + end_record(inner.markers, 3) + "\r\n")
    with pytest.raises(ValueError, match="sink"):
        await _handle_app_cmd(session, statuses)
    assert statuses == [3]


@pytest.mark.asyncio
async def test_plain_expect_on_the_handle_still_calls_the_session_s_expect():
    session, inner, _commands, outputs = await app_session()
    inner.expect = AsyncMock(return_value="x")
    assert await session.expect("x") == "x"
    inner.expect.assert_awaited_once()
    assert outputs[-1] == ("x", LogMode.NORMAL)


@pytest.mark.asyncio
async def test_the_app_line_validates_and_refuses_as_expect_does():
    session, inner, _commands, _outputs = await app_session()
    statuses: list[int] = []
    pending = end_record(inner.markers, 3) + "\r\n"
    inner.feed(pending)
    with pytest.raises(ValueError, match="NaN") as plain:
        await session.expect(PROMPT, timeout=float("nan"))
    with pytest.raises(type(plain.value), match=re.escape(str(plain.value))):
        await _handle_app_cmd(session, statuses, timeout=float("nan"))
    with active_context(dry_run=True), pytest.raises(CommandNotRunError) as dry:
        await session.expect(PROMPT)
    with (
        active_context(dry_run=True),
        pytest.raises(type(dry.value), match=re.escape(str(dry.value))),
    ):
        await _handle_app_cmd(session, statuses)
    assert statuses == []
    assert list(inner._chunks) == [pending]


async def _exited_app() -> DialectStreamSession:
    s = await _launch_session(app_greets=True, app_exits_on={"bye\n": 0})
    await _launch(s, PROMPT)
    await s.send("bye\n")
    await s.expect(s._end_pattern)
    return s


@pytest.mark.asyncio
async def test_leave_app_with_nothing_types_nothing():
    s = await _exited_app()
    before = len(s.shell.writes)
    reply = await s._leave_app(
        typing=AppLeave.NOTHING, deadline=app_shell_mod._EXIT_RECOVERY_TIMEOUT
    )
    assert reply is None
    assert s.shell.writes[before:] == []
    assert s.alive
    assert not s._needs_recovery
    first = await s.run_cmd(cmd="echo one")
    second = await s.run_cmd(cmd="echo two")
    assert (first.output, first.retcode) == ("bash:echo one", 0)
    assert (second.output, second.retcode) == ("bash:echo two", 0)


@pytest.mark.asyncio
async def test_leave_app_with_nothing_keeps_a_flag_a_cancelled_read_left():
    s = await _exited_app()
    s._needs_recovery = True
    before = len(s.shell.writes)
    await s._leave_app(typing=AppLeave.NOTHING, deadline=app_shell_mod._EXIT_RECOVERY_TIMEOUT)
    assert s.shell.writes[before:] == []
    assert s._needs_recovery
