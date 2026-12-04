"""The dialect fake's persistent stream: one consuming reader, a pending launch frame."""

import asyncio

import pytest

from otto.host import session as session_mod
from otto.host.command_frame import BashFrame
from tests._fixtures.dialect_shell import DialectShell, opened_stream_session

_APP = {"app_launch": "mysql\n", "app_prompt": "mysql> ", "app_quit": "quit\n"}


async def _framed_launch(s, m) -> None:
    await s.send(BashFrame().frame("mysql", m=m))


async def _probe(s) -> None:
    await s.send(BashFrame().recover(s.markers))


@pytest.mark.asyncio
async def test_two_runs_are_exact_and_leave_only_the_record_s_newline():
    s = await opened_stream_session()
    first = await s.run_cmd(cmd="echo one")
    second = await s.run_cmd(cmd="echo two")
    assert (first.output, first.retcode) == ("bash:echo one", 0)
    assert (second.output, second.retcode) == ("bash:echo two", 0)
    assert s._reader.unmatched == "\n"


@pytest.mark.asyncio
async def test_a_scripted_command_answers_with_its_output_and_status():
    shell = DialectShell(replies={"mysql": ("bash: mysql: command not found", 127)})
    s = await opened_stream_session(shell)
    result = await s.run_cmd(cmd="mysql")
    assert (result.output, result.retcode) == ("bash: mysql: command not found", 127)


@pytest.mark.asyncio
@pytest.mark.timeout(5)
async def test_a_silent_console_fails_the_read_at_once():
    s = await opened_stream_session()
    with pytest.raises(asyncio.TimeoutError):
        await s.expect("never", timeout=30)


@pytest.mark.asyncio
async def test_what_was_read_past_a_match_stays_for_the_next_read():
    s = await opened_stream_session()
    s.feed("a> b> ")
    assert await s.expect("> ") == "a> "
    assert await s.expect("> ") == "b> "


@pytest.mark.asyncio
async def test_a_bare_launch_line_starts_the_app_with_nothing_pending():
    shell = DialectShell(app_banner="hi\n", **_APP)
    s = await opened_stream_session(shell)
    await s.send("mysql\n")
    assert await s.expect("mysql> ") == "hi\nmysql> "
    assert shell.mode == "app"
    assert shell.pending is None


@pytest.mark.asyncio
async def test_a_framed_launch_prints_begin_then_the_app_and_owes_its_end_record():
    shell = DialectShell(app_banner="hi\n", **_APP)
    s = await opened_stream_session(shell)
    m = s.markers
    await _framed_launch(s, m)
    assert shell.pending is not None
    assert shell.pending.cmd == "mysql"
    assert await s.expect("mysql> ") == f"{shell.ps1}{m.begin}\nhi\nmysql> "
    assert s._reader.unmatched == ""


@pytest.mark.asyncio
async def test_the_pipe_spelling_of_the_launch_is_recognised():
    shell = DialectShell(**_APP)
    s = await opened_stream_session(shell, terminal=False)
    m = s.markers
    await s.send(BashFrame().frame(BashFrame().quoted_body(cmd="mysql"), m=m))
    assert shell.mode == "app"


@pytest.mark.asyncio
@pytest.mark.parametrize("end_with_probe", [False, True])
async def test_the_quit_line_prints_the_owed_end_record_then_the_shell_answers(
    end_with_probe, monkeypatch
):
    for name in ("_RECOVERY_TIMEOUT", "_RECOVERY_SETTLE", "_RECOVERY_PROBE_TIMEOUT"):
        monkeypatch.setattr(session_mod, name, 0.01)
    shell = DialectShell(end_with_probe=end_with_probe, **_APP)
    s = await opened_stream_session(shell)
    await _framed_launch(s, s.markers)
    await s.expect("mysql> ")
    await s.send("quit\n")
    # Held: nothing is queued by the quit line itself; otherwise the record is.
    assert list(s._chunks) == ([] if end_with_probe else [f"{s.markers.end_prefix}0__\n"])
    await s._confirm_recovered()
    assert s.alive
    assert shell.pending is None
    assert s._reader.unmatched == "\n"
    first = await s.run_cmd(cmd="echo one")
    second = await s.run_cmd(cmd="echo two")
    assert (first.output, first.retcode) == ("bash:echo one", 0)
    assert (second.output, second.retcode) == ("bash:echo two", 0)


@pytest.mark.asyncio
async def test_a_held_end_record_is_released_by_the_next_probe_only_and_once():
    shell = DialectShell(end_with_probe=True, **_APP)
    s = await opened_stream_session(shell)
    m = s.markers
    await _framed_launch(s, m)
    await s.expect("mysql> ")
    await s.send("quit\n")
    await s.send(BashFrame().frame("echo one", m=m))
    assert "".join(s._chunks).count(m.end_prefix) == 1  # the frame's own END only
    assert not "".join(s._chunks).startswith(m.end_prefix)
    s._chunks.clear()
    await _probe(s)
    assert "".join(s._chunks).count(m.end_prefix) == 1
    assert "".join(s._chunks).startswith(m.end_prefix)
    s._chunks.clear()
    await _probe(s)
    assert m.end_prefix not in "".join(s._chunks)


@pytest.mark.asyncio
async def test_an_app_that_exits_on_its_own_hands_back_its_end_record():
    shell = DialectShell(**_APP)
    s = await opened_stream_session(shell)
    m = s.markers
    await _framed_launch(s, m)
    await s.expect("mysql> ")
    assert shell.app_exits(3) == f"{m.end_prefix}3__\n"
    assert shell.mode == "bash"


@pytest.mark.asyncio
@pytest.mark.timeout(5)
async def test_the_app_answers_scripted_lines_and_is_silent_otherwise():
    shell = DialectShell(app_replies={"SELECT 1\n": "SELECT 1\n1\n"}, **_APP)
    s = await opened_stream_session(shell)
    await s.send("mysql\n")
    await s.expect("mysql> ")
    await s.send("SELECT 1\n")
    assert await s.expect("mysql> ") == "SELECT 1\n1\nmysql> "
    await s.send("SELECT 2\n")
    with pytest.raises(asyncio.TimeoutError):
        await s.expect("mysql> ", timeout=30)


@pytest.mark.asyncio
@pytest.mark.parametrize("dies", [True, False])
async def test_an_interrupt_ends_the_app_only_when_it_dies_on_one(dies):
    shell = DialectShell(app_dies_on_interrupt=dies, **_APP)
    s = await opened_stream_session(shell)
    await _framed_launch(s, s.markers)
    await s.expect("mysql> ")
    await s.send("\x03")
    assert not s._chunks
    assert s._reader.unmatched == ""
    if dies:
        assert shell.mode == "bash"
        assert shell.pending is None
    else:
        assert shell.mode == "app"
    with pytest.raises(asyncio.TimeoutError):
        await s.expect("never", timeout=30)


@pytest.mark.asyncio
@pytest.mark.timeout(5)
async def test_app_greets_false_prints_nothing_for_the_launch():
    shell = DialectShell(app_greets=False, **_APP)
    s = await opened_stream_session(shell)
    await _framed_launch(s, s.markers)
    assert shell.pending is not None
    with pytest.raises(asyncio.TimeoutError):
        await s.expect(".", timeout=30)


@pytest.mark.asyncio
async def test_a_lost_transport_keeps_what_arrived_then_ends_the_read():
    s = await opened_stream_session()
    s.feed("x")
    s.lose_transport()
    await s.send(BashFrame().frame("echo one", m=s.markers))
    assert await s.expect("x") == "x"
    with pytest.raises(asyncio.IncompleteReadError):
        await s.expect("y")
    assert not s.alive
    assert s._reader.unmatched == ""


@pytest.mark.asyncio
@pytest.mark.timeout(5)
async def test_block_when_silent_blocks_a_read_until_cancelled():
    s = await opened_stream_session()
    s.block_when_silent = True
    task = asyncio.ensure_future(s.expect("x"))
    await s.blocked.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.asyncio
async def test_on_write_runs_before_the_shell_sees_the_write():
    s = await opened_stream_session()
    seen = list(s.shell.writes)

    async def refuse(text: str) -> None:
        raise OSError("no")

    s.on_write = refuse
    with pytest.raises(OSError, match="no"):
        await s.send("hello\n")
    assert s.shell.writes == seen


@pytest.mark.asyncio
async def test_a_line_that_ends_the_app_prints_its_output_then_the_end_record():
    shell = DialectShell(app_replies={"bye\n": "closing\n"}, app_exits_on={"bye\n": 3}, **_APP)
    s = await opened_stream_session(shell)
    m = s.markers
    await _framed_launch(s, m)
    await s.expect("mysql> ")
    await s.send("bye\n")
    assert "".join(s._chunks) == f"closing\n{m.end_prefix}3__\n"
    assert shell.mode == "bash"
    assert shell.pending is None


@pytest.mark.asyncio
@pytest.mark.timeout(5)
async def test_a_stray_line_at_the_shell_is_answered_or_blocks_it():
    shell = DialectShell(app_exits_on={"bye\n": 0}, stray_blocks=frozenset({"cat\n"}), **_APP)
    s = await opened_stream_session(shell)
    await _framed_launch(s, s.markers)
    await s.expect("mysql> ")
    await s.send("bye\n")
    s._chunks.clear()
    await s.send("SELECT 1\n")
    assert "".join(s._chunks) == "bash:SELECT 1\n" + shell.ps1
    s._chunks.clear()
    await s.send("cat\n")
    await _probe(s)
    assert list(s._chunks) == []
