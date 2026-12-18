"""Unit tests for leaving an application shell, and the status it ended with.

On a frame that reports an application's end the leave takes what is already
pending, and types nothing when the END record is there; otherwise it types
the quit line once and reads to the END record, keeping its status
(``app.exit_status``). ``app.raise_for_status()`` raises for a known
non-zero status, and leaving the block never does. A frame that cannot
report an end leaves as it always did.
"""

import asyncio
import logging
import re

import pytest
from telnetlib3.stream_reader import TelnetReader

from otto.errors import OttoError
from otto.host.app_shell import (
    AppShellExitedError,
    AppShellLaunchError,
    AppShellStatusError,
    AppShellTimeoutError,
)
from otto.host.command_frame import ZephyrFrame
from otto.host.session import ShellSession, TelnetSession
from otto.logger.mode import LogMode
from tests._fixtures.dialect_shell import DialectShell, DialectStreamSession, opened_stream_session
from tests._fixtures.fake_shell import end_record_for
from tests.conftest import active_context
from tests.unit.host._sessions import (
    Unbracketed,
    app_session,
    confirms_fail_fast,
    host_session,
)
from tests.unit.host._telnet_fakes import stream_client
from tests.unit.host.test_app_shell import DemoShell, _is_recovery_probe, _launch_writes


def _shell(**kw) -> DialectShell:
    """A mysql-like app: launched by ``mysql``, prompting ``mysql> ``, left by ``quit``."""
    return DialectShell(
        **{
            "app_launch": "mysql\n",
            "app_prompt": "mysql> ",
            "app_quit": "quit\n",
            "app_dies_on_interrupt": True,
            **kw,
        }
    )


async def _app(*, command_frame=None, **kw):
    """(session, inner, commands, outputs) over :func:`_shell` with *kw*, on *command_frame*."""
    session_kw = {} if command_frame is None else {"command_frame": command_frame}
    return await app_session(_shell(**kw), **session_kw)


def _after_launch(inner: DialectStreamSession) -> list[str]:
    """What was written after the application's one framed launch."""
    writes = inner.shell.writes
    (launch_at,) = _launch_writes(writes)
    return writes[launch_at + 1 :]


async def _runs_true(session) -> None:
    result = (await session.run("true")).only
    assert (result.output, result.retcode) == ("bash:true", 0)


class _NoSuchApp(DemoShell):
    """A launch the fake answers as an ordinary command: it ends before any prompt."""

    launch = "nosuch"


# --------------------------------------------------------------------------- #
# the normal leave: the quit line once, read to the application's end
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
@pytest.mark.parametrize("prompt_now", [False, True], ids=["prompt_later", "prompt_at_once"])
async def test_a_normal_leave_types_the_quit_line_then_waits_for_the_app_to_end(prompt_now):
    session, inner, _commands, _outputs = await _app()
    if prompt_now:
        # The shell's prompt follows the END record at once, in the same chunk.
        reply = inner.shell.reply

        def with_prompt() -> str | None:
            text = reply()
            quitting = inner.shell.writes[-1] == "quit\n"
            return text + inner.shell.ps1 if text is not None and quitting else text

        inner.shell.reply = with_prompt
    async with DemoShell(session) as app:
        pass
    assert _after_launch(inner) == ["quit\n"]
    assert app.exit_status == 0
    assert app.raise_for_status() is app
    assert inner.alive
    assert not inner._needs_recovery
    assert inner._app_shell is None
    await _runs_true(session)
    await _runs_true(session)


@pytest.mark.asyncio
async def test_the_quit_s_status_is_kept():
    session, inner, _commands, _outputs = await _app(
        app_replies={"quit\n": "Bye\n"}, app_exits_on={"quit\n": 3}
    )
    async with DemoShell(session) as app:
        pass
    assert _after_launch(inner) == ["quit\n"]
    assert app.exit_status == 3
    with pytest.raises(AppShellStatusError) as caught:
        app.raise_for_status()
    error = caught.value
    assert isinstance(error, OttoError)
    assert isinstance(error, RuntimeError)
    assert (error.retcode, error.output) == (3, "Bye")
    assert str(error) == "DemoShell: the application ended with status 3: Bye"
    await _runs_true(session)


@pytest.mark.asyncio
async def test_an_app_that_already_ended_is_left_without_typing():
    session, inner, _commands, outputs = await _app()
    async with DemoShell(session) as app:
        # The application ends on its own; its END record is pending at the leave.
        inner.feed("bye now\n" + inner.shell.app_exits(4))
    assert _after_launch(inner) == []
    assert app.exit_status == 4
    with pytest.raises(AppShellStatusError) as caught:
        app.raise_for_status()
    assert caught.value.output == "bye now"
    # The pending text is the leave's output, logged once.
    assert outputs.count(("bye now", LogMode.QUIET)) == 1
    assert not inner._needs_recovery
    await _runs_true(session)
    await _runs_true(session)


@pytest.mark.asyncio
async def test_an_exit_a_cmd_saw_is_left_without_typing():
    session, inner, _commands, _outputs = await _app(
        app_replies={"bye\n": "closing\n"}, app_exits_on={"bye\n": 3}
    )
    async with DemoShell(session) as app:
        with pytest.raises(AppShellExitedError):
            await app.cmd("bye")
        assert app.exit_status == 3
        before = list(inner.shell.writes)
    assert inner.shell.writes == before
    assert app.exit_status == 3
    with pytest.raises(AppShellStatusError) as caught:
        app.raise_for_status()
    assert (caught.value.retcode, caught.value.output) == (3, "closing")
    await _runs_true(session)


@pytest.mark.asyncio
async def test_an_end_record_split_across_the_pending_take_is_still_read():
    # The quit line is not one the fake's application answers: the rest of
    # the record arrives when it is written, as the test feeds it.
    session, inner, _commands, outputs = await _app(app_quit="never\n")
    async with DemoShell(session) as app:
        record = end_record_for(inner.shell.pending, 3) + "\n"
        half = len(inner.markers.end_prefix) // 2

        async def on_write(text: str) -> None:
            if text == "quit\n":
                inner.feed(record[half:])

        inner.feed("closing\n" + record[:half])
        inner.on_write = on_write
    inner.on_write = None
    # Half a record is no end: the quit line is typed, once.
    assert _after_launch(inner) == ["quit\n"]
    assert app.exit_status == 3
    with pytest.raises(AppShellStatusError) as caught:
        app.raise_for_status()
    assert caught.value.output == "closing"
    assert outputs.count(("closing", LogMode.QUIET)) == 1
    # The fake's console back at its shell, as the record said.
    inner.shell.app_exits(3)
    await _runs_true(session)


@pytest.mark.asyncio
async def test_the_leave_s_read_does_not_end_at_the_application_s_prompt():
    session, inner, _commands, _outputs = await _app(
        app_replies={"quit\n": "bye\nmysql> "}, app_exits_on={"quit\n": 5}
    )
    async with DemoShell(session) as app:
        pass
    assert _after_launch(inner) == ["quit\n"]
    assert app.exit_status == 5
    with pytest.raises(AppShellStatusError) as caught:
        app.raise_for_status()
    assert caught.value.output == "bye\nmysql> "
    await _runs_true(session)


@pytest.mark.asyncio
@pytest.mark.parametrize("blocks", [False, True], ids=["not_a_command", "blocks_the_shell"])
async def test_an_app_that_ends_without_reading_its_quit_line_is_pinned(blocks, monkeypatch):
    """The application ends as its quit line is written, so the shell receives the line.

    The leave cannot tell: ``exit_status`` is the application's own end, and
    nothing reads the shell's reply to the line at the leave. The next
    command meets whatever the shell did with it: here either a line the
    shell cannot run (it prints an error, and the next ``run`` skips it), or
    a line that leaves the shell blocked (the next ``run`` times out and the
    session is dead). Not modelled: a quit line that is also a shell command
    ending the shell (``exit``), which the fake's shell does not run.
    """
    if blocks:
        # Only the next run's stop must fail fast; the leave must succeed
        # under its own default bound.
        confirms_fail_fast(monkeypatch, leave=False)
    session, inner, _commands, _outputs = await _app(
        stray_blocks=frozenset({"quit\n"}) if blocks else frozenset()
    )
    async with DemoShell(session) as app:

        async def on_write(text: str) -> None:
            if text == "quit\n":
                inner.feed(inner.shell.app_exits(0))

        inner.on_write = on_write
    inner.on_write = None
    assert _after_launch(inner) == ["quit\n"]
    assert app.exit_status == 0
    assert inner.alive
    assert not inner._needs_recovery
    if blocks:
        await session.run("true")
        assert not inner.alive
    else:
        assert any("bash:quit\n" in chunk for chunk in inner._chunks)
        await _runs_true(session)
        await _runs_true(session)


@pytest.mark.asyncio
async def test_an_app_that_ignores_the_quit_line_is_left_by_an_interrupt(caplog):
    # The fake's silent read fails at once: the application's timeout is spent
    # without a wait, and the interrupt ends it.
    session, inner, _commands, _outputs = await _app(app_quit="never\n")
    with caplog.at_level("WARNING", logger="otto.host.session"):
        async with DemoShell(session) as app:
            pass
    assert _after_launch(inner)[:2] == ["quit\n", "\x03"]
    assert app.exit_status is None
    assert app.raise_for_status() is app
    warned = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert any("did not end within" in r.getMessage() for r in warned)
    assert inner.alive
    assert not inner._needs_recovery
    await _runs_true(session)


@pytest.mark.asyncio
async def test_an_app_that_ignores_the_quit_line_and_the_interrupt_leaves_the_session_dead(
    monkeypatch,
):
    confirms_fail_fast(monkeypatch)
    session, inner, _commands, _outputs = await _app(
        app_quit="never\n", app_dies_on_interrupt=False
    )
    async with DemoShell(session) as app:
        pass
    assert _after_launch(inner)[:2] == ["quit\n", "\x03"]
    assert app.exit_status is None
    assert not inner.alive
    assert inner._app_shell is None


# --------------------------------------------------------------------------- #
# the abnormal leave
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_an_abnormal_leave_has_no_status():
    session, inner, _commands, _outputs = await _app()
    app = DemoShell(session)
    with pytest.raises(AppShellTimeoutError):
        async with app:
            await app.cmd("SELECT 1")
    assert "quit\n" not in inner.shell.writes
    assert "\x03" in inner.shell.writes
    assert app.exit_status is None
    assert app.raise_for_status() is app


@pytest.mark.asyncio
async def test_a_status_already_seen_survives_an_abnormal_leave():
    session, inner, _commands, _outputs = await _app(
        app_replies={"bye\n": "closing"}, app_exits_on={"bye\n": 3}
    )
    logged = session._log_output

    def output_log(text: str, mode: LogMode) -> None:
        if text == "closing":
            raise ValueError("log sink failed")
        logged(text, mode)

    session._log_output = output_log
    apps: list[DemoShell] = []

    async def attach() -> None:
        async with DemoShell(session) as app:
            apps.append(app)
            await app.cmd("bye")

    with pytest.raises(ValueError, match="log sink failed"):
        await attach()
    assert apps[0]._broken
    assert apps[0].exit_status == 3
    # The end was read, so the leave typed nothing.
    assert inner.shell.writes[-1] == "bye\n"
    session._log_output = logged
    await _runs_true(session)


# --------------------------------------------------------------------------- #
# dry run, a lost transport, the log
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_a_dry_run_leave_announces_and_reads_nothing():
    session, inner, commands, _outputs = await _app()
    app = DemoShell(session)
    app._take_lock(session)
    await app._start(session, app._launch_line(session))
    pending = inner.shell.app_exits(2)
    inner.feed(pending)
    with active_context(dry_run=True):
        await app._exit()
    assert ("[DRY RUN] send('quit\\n')", LogMode.NORMAL) in commands
    assert _after_launch(inner) == []
    assert list(inner._chunks) == [pending]
    assert app.exit_status is None
    assert inner._app_shell is None


@pytest.mark.asyncio
async def test_a_lost_transport_during_the_leave_leaves_the_session_dead(caplog):
    session, inner, _commands, _outputs = await _app()
    with caplog.at_level(logging.WARNING, logger="otto.host.session"):
        async with DemoShell(session) as app:
            inner.lose_transport()
    assert any(
        "the connection was lost while the application was quitting; its exit status is unknown"
        in r.message
        for r in caplog.records
    )
    assert not inner.alive
    assert app.exit_status is None
    # The quit line was written; nothing came back, and nothing more was typed.
    assert _after_launch(inner) == ["quit\n"]
    assert inner._app_shell is None


@pytest.mark.asyncio
async def test_log_never_keeps_the_leave_s_output_out_of_the_log():
    kw = {"app_replies": {"quit\n": "Bye\n"}, "app_exits_on": {"quit\n": 0}}
    session, _inner, commands, outputs = await app_session(
        _shell(**kw), fold_log=lambda _mode: LogMode.NEVER
    )
    async with DemoShell(session) as app:
        pass
    assert app.exit_status == 0
    assert outputs == []
    assert not [text for text, _mode in commands if text == "quit"]
    # The same leave under the run's default mode (QUIET) logs both.
    session, _inner, commands, outputs = await app_session(_shell(**kw))
    async with DemoShell(session):
        pass
    assert ("quit", LogMode.QUIET) in commands
    assert ("Bye", LogMode.QUIET) in outputs


# --------------------------------------------------------------------------- #
# a frame that cannot report an application's end
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_a_frame_that_cannot_report_an_end_leaves_as_before(monkeypatch):
    confirms_fail_fast(monkeypatch)
    inner = await opened_stream_session(_shell())
    await inner.send("python3\n")
    await inner.enter_frame(frame=ZephyrFrame())
    session = host_session(
        "app", inner, lambda _t, _m: None, lambda _t, _m: None, lambda _name: None
    )
    before = len(inner.shell.writes)
    async with DemoShell(session) as app:
        pass
    typed = inner.shell.writes[before:]
    # The bare launch, the quit line, then only the frame's recovery probes:
    # no END record is read and nothing is interrupted. The fake's console
    # returns to bash on the quit, so its Zephyr probe is never answered.
    assert typed[:2] == ["mysql\n", "quit\n"]
    assert typed[2:]
    assert all("_RECOVER__" in w for w in typed[2:])
    assert app.exit_status is None
    assert app.raise_for_status() is app
    # The unanswered confirm left the session dead, and unlocked.
    assert not inner.alive
    assert inner._app_shell is None


# --------------------------------------------------------------------------- #
# exit_status and last_app over a run's life
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_exit_status_is_none_while_running_and_after_a_failed_launch():
    session, _inner, _commands, _outputs = await _app()
    failed = _NoSuchApp(session)
    with pytest.raises(AppShellLaunchError):
        async with failed:
            pytest.fail("the body must not run")
    assert failed.exit_status is None
    assert failed.raise_for_status() is failed
    async with DemoShell(session) as app:
        assert app.exit_status is None
    assert app.exit_status == 0


@pytest.mark.asyncio
async def test_last_app_is_none_until_a_launch_succeeds_then_stays():
    session, _inner, _commands, _outputs = await _app()
    assert session.last_app is None
    with pytest.raises(AppShellLaunchError):
        async with _NoSuchApp(session):
            pytest.fail("the body must not run")
    assert session.last_app is None
    async with DemoShell(session) as app:
        assert session.last_app is app
    assert session.last_app is app
    with pytest.raises(AppShellLaunchError):
        async with _NoSuchApp(session):
            pytest.fail("the body must not run")
    assert session.last_app is app


@pytest.mark.asyncio
async def test_last_app_is_read_through_every_handle_of_one_session():
    session, inner, _commands, _outputs = await _app()
    other = host_session(
        "other", inner, lambda _t, _m: None, lambda _t, _m: None, lambda _name: None
    )
    async with DemoShell(session) as app:
        assert other.last_app is app
    assert other.last_app is app


@pytest.mark.asyncio
async def test_an_app_is_typed_nothing_when_its_end_is_pending_after_a_cmd():
    session, inner, _commands, _outputs = await _app(app_replies={"show\n": "1\n"})
    async with DemoShell(session) as app:
        assert (await app.cmd("show")).output == "1"
        inner.feed(inner.shell.app_exits(0))
        typed = len(inner.shell.writes)
    assert len(inner.shell.writes) == typed
    assert app.exit_status == 0


def test_the_status_error_carries_its_status_and_output():
    error = AppShellStatusError("m", retcode=2, output="o")
    assert (str(error), error.retcode, error.output) == ("m", 2, "o")


class _ExitsNonZero(DemoShell):
    """A subclass whose own quit line makes the application exit non-zero."""

    quit_cmd = "fail"


@pytest.mark.asyncio
async def test_a_subclass_quit_that_exits_non_zero_is_kept_and_leaving_does_not_raise():
    session, inner, _commands, _outputs = await _app(app_exits_on={"fail\n": 1})
    async with _ExitsNonZero(session) as app:
        pass
    assert _after_launch(inner) == ["fail\n"]
    assert app.exit_status == 1
    with pytest.raises(AppShellStatusError):
        app.raise_for_status()


# --------------------------------------------------------------------------- #
# what the leave and cmd() share: a pending end, the record before the log
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_a_cmd_on_an_app_that_already_ended_types_nothing():
    session, inner, commands, _outputs = await _app()
    async with DemoShell(session) as app:
        inner.feed("closing\n" + inner.shell.app_exits(6))
        with pytest.raises(AppShellExitedError) as caught:
            await app.cmd("SELECT 1")
        assert app.exit_status == 6
    assert _after_launch(inner) == []
    assert (caught.value.retcode, caught.value.output) == (6, "closing")
    assert str(caught.value) == (
        "DemoShell: the application had already exited with status 6; "
        "'SELECT 1' was not sent: closing"
    )
    # The line was never typed, so it is not logged as a command either.
    assert not [text for text, _mode in commands if text == "SELECT 1"]
    await _runs_true(session)


@pytest.mark.asyncio
async def test_what_follows_a_pending_end_record_stays_for_the_next_read():
    session, inner, _commands, _outputs = await _app()
    async with DemoShell(session) as app:
        inner.feed("bye\n" + inner.shell.app_exits(0) + inner.shell.ps1)
    assert app.exit_status == 0
    seen = await session.expect(re.compile(re.escape(inner.shell.ps1)), timeout=5.0)
    assert seen == "\n" + inner.shell.ps1


@pytest.mark.asyncio
async def test_a_log_sink_that_raises_during_the_leave_keeps_the_status_and_no_flag():
    session, inner, _commands, _outputs = await _app(
        app_replies={"quit\n": "Bye"}, app_exits_on={"quit\n": 3}
    )
    logged = session._log_output

    def output_log(text: str, mode: LogMode) -> None:
        if text == "Bye":
            raise ValueError("log sink failed")
        logged(text, mode)

    app = DemoShell(session)
    with pytest.raises(ValueError, match="log sink failed"):
        async with app:
            session._log_output = output_log
    session._log_output = logged
    assert app.exit_status == 3
    assert inner.alive
    assert not inner._needs_recovery
    await _runs_true(session)


@pytest.mark.asyncio
async def test_a_leave_whose_timed_out_take_holds_the_end_record_ends_normally(caplog, monkeypatch):
    session, inner, _commands, _outputs = await _app(app_quit="never\n")
    async with DemoShell(session) as app:
        # On a terminal the take begins with the quit line's echo, which the
        # leave's output never holds.
        record = "quit\nbye\n" + end_record_for(inner.shell.pending, 5) + "\n"
        take = inner._take_unread
        takes = [0]

        async def take_unread() -> str:
            # The look before the quit line consumes nothing: the one take is
            # the one after the read's budget ran out, and finds the record.
            takes[0] += 1
            return record if takes[0] == 1 else await take()

        monkeypatch.setattr(inner, "_take_unread", take_unread)
        caplog.set_level("WARNING", logger="otto.host.session")
    assert _after_launch(inner) == ["quit\n"]
    assert app.exit_status == 5
    with pytest.raises(AppShellStatusError) as caught:
        app.raise_for_status()
    assert caught.value.output == "bye"
    assert not [r for r in caplog.records if r.levelno == logging.WARNING]
    assert inner.alive
    assert not inner._needs_recovery


@pytest.mark.asyncio
async def test_a_quit_echo_after_a_pending_partial_line_is_dropped():
    session, inner, _commands, _outputs = await _app(
        app_replies={"quit\n": "quit\nBye"}, app_exits_on={"quit\n": 3}
    )
    async with DemoShell(session) as app:
        # An unfinished line (only a colour reset) is pending at the leave.
        inner.feed("\x1b[0m")
    with pytest.raises(AppShellStatusError) as caught:
        app.raise_for_status()
    assert caught.value.output == "Bye"


# --------------------------------------------------------------------------- #
# the probe paths that remain: a frame that cannot bracket, the fallback interrupt
# --------------------------------------------------------------------------- #
async def _leave_held_at(inner: DialectStreamSession, session, blocks) -> None:
    """Enter, then cancel the leave while the write *blocks* picks is held."""
    held = asyncio.Event()

    async def on_write(text: str) -> None:
        if blocks(text):
            held.set()
            await asyncio.Event().wait()

    async def attach() -> None:
        async with DemoShell(session):
            inner.on_write = on_write

    task = asyncio.create_task(attach())
    await held.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    inner.on_write = None
    assert inner._needs_recovery
    assert inner._app_shell is None


async def _leave_failing_at(inner: DialectStreamSession, session, fails) -> None:
    """Enter, then make the write *fails* picks raise during the leave."""

    async def on_write(text: str) -> None:
        if fails(text):
            raise OSError("write failed")

    with pytest.raises(OSError, match="write failed"):
        async with DemoShell(session):
            inner.on_write = on_write
    inner.on_write = None
    assert inner._needs_recovery
    assert inner._app_shell is None


@pytest.mark.asyncio
async def test_an_unbracketed_leave_cancelled_in_its_confirm_is_flagged():
    session, inner, _commands, _outputs = await _app(command_frame=Unbracketed())
    await _leave_held_at(inner, session, _is_recovery_probe)
    assert "quit\n" in inner.shell.writes


@pytest.mark.asyncio
async def test_an_unbracketed_leave_whose_confirm_fails_to_write_is_flagged():
    session, inner, _commands, _outputs = await _app(command_frame=Unbracketed())
    await _leave_failing_at(inner, session, _is_recovery_probe)


@pytest.mark.asyncio
async def test_a_fallback_interrupt_cancelled_in_its_interrupt_is_flagged():
    session, inner, _commands, _outputs = await _app(app_quit="never\n")
    await _leave_held_at(inner, session, lambda text: text == "\x03")


@pytest.mark.asyncio
async def test_a_fallback_interrupt_whose_interrupt_fails_to_write_is_flagged():
    session, inner, _commands, _outputs = await _app(app_quit="never\n")
    await _leave_failing_at(inner, session, lambda text: text == "\x03")


@pytest.mark.asyncio
async def test_a_cmd_cancelled_while_its_timeout_takes_the_unread_text_is_flagged(monkeypatch):
    session, inner, _commands, _outputs = await _app()
    held = asyncio.Event()
    take = inner._take_unread
    takes = [0]

    async def take_unread() -> str:
        # The look before the line consumes nothing: the one take is the timeout's.
        takes[0] += 1
        held.set()
        await asyncio.Event().wait()
        return ""

    async with DemoShell(session) as app:
        monkeypatch.setattr(inner, "_take_unread", take_unread)
        # No reply is scripted for the line: its read times out at once.
        task = asyncio.ensure_future(app.cmd("SELECT 1"))
        await held.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert inner._needs_recovery
        monkeypatch.setattr(inner, "_take_unread", take)
    assert inner._app_shell is None


@pytest.mark.asyncio
async def test_a_cmd_whose_timed_out_take_holds_the_end_record_drops_its_echo(monkeypatch):
    session, inner, _commands, _outputs = await _app()
    async with DemoShell(session) as app:
        record = "SELECT 1\nclosing\n" + end_record_for(inner.shell.pending, 2) + "\n"
        take = inner._take_unread
        queued = [record]

        async def take_unread() -> str:
            return queued.pop() if queued else await take()

        monkeypatch.setattr(inner, "_take_unread", take_unread)
        # No reply is scripted for the line: its read times out at once.
        with pytest.raises(AppShellExitedError) as caught:
            await app.cmd("SELECT 1")
    assert (caught.value.retcode, caught.value.output) == (2, "closing")


# --------------------------------------------------------------------------- #
# a transport that cannot look at what has arrived
# --------------------------------------------------------------------------- #
class _NoLook(DialectStreamSession):
    """A stream session without the look: the base hook, as a custom transport has it."""

    _arrived_unread = ShellSession._arrived_unread


async def _no_look(**kw):
    inner = _NoLook(_shell(**kw))
    await inner._ensure_initialized()
    session = host_session(
        "app", inner, lambda _t, _m: None, lambda _t, _m: None, lambda _name: None
    )
    return session, inner


@pytest.mark.asyncio
async def test_without_the_look_a_cmd_types_its_line_and_loses_nothing_pending():
    session, inner = await _no_look()
    async with DemoShell(session) as app:
        inner.feed("closing\n" + inner.shell.app_exits(2))
        with pytest.raises(AppShellExitedError) as caught:
            await app.cmd("SELECT 1")
    assert _after_launch(inner) == ["SELECT 1\n"]
    assert (caught.value.retcode, caught.value.output) == (2, "closing")


@pytest.mark.asyncio
async def test_without_the_look_the_leave_types_its_quit_line_and_loses_nothing_pending():
    session, inner = await _no_look()
    async with DemoShell(session) as app:
        inner.feed("closing\n" + inner.shell.app_exits(2))
    assert _after_launch(inner) == ["quit\n"]
    assert app.exit_status == 2
    with pytest.raises(AppShellStatusError) as caught:
        app.raise_for_status()
    assert caught.value.output == "closing"


@pytest.mark.asyncio
async def test_a_telnet_look_leaves_a_split_character_to_decode_whole():
    reader = TelnetReader()
    writer = object()
    session = TelnetSession(reader=reader, writer=writer, client=stream_client(reader, writer))
    reader.feed_data(b"abc\xc3")
    assert await session._arrived_unread() == "abc"
    assert await session._arrived_unread() == "abc"
    reader.feed_data(b"\xa9!")
    text = await session.read_transport_until(pattern=re.compile("!"))
    assert text == "abc\N{LATIN SMALL LETTER E WITH ACUTE}!"
