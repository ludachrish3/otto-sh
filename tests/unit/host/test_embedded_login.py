"""``login`` on an embedded host: the board's one shell, bridged to the user's terminal.

Driven against :class:`~tests._fixtures.zephyr_board.ZephyrBoard`, which
serves one client at a time and records what is typed into its shell, with a
pty as the user's terminal.
"""

import asyncio
import contextlib
import os
import signal
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from otto import lifecycle
from otto.host import interact
from otto.host.command_frame import ZephyrFrame
from otto.host.connections import TelnetTarget
from otto.host.element import Element
from otto.host.embedded_filesystem import FatRamFileSystem
from otto.host.embedded_host import EmbeddedHost, ZephyrHost
from otto.host.errors import ConsoleError, SessionSetupError, UnsupportedOptionError
from otto.host.options import ConsoleOptions, TelnetOptions
from otto.host.session_setup import SESSION_SETUPS, SessionSetup, register_session_setup
from otto.host.telnet import _live_console_transports
from otto.host.transport import HopTransportTornDownError
from otto.logger.mode import LogMode
from otto.utils import wait_for_async
from tests._fixtures.paths import ensure_custom_hosts_on_path
from tests._fixtures.zephyr_board import ZephyrBoard, zephyr_board
from tests.conftest import active_context

ensure_custom_hosts_on_path()
from custom_hosts.zephyr_inline import ZephyrInlineRetcodeFrame

pytestmark = [pytest.mark.asyncio, pytest.mark.timeout(30)]

_HOOK = "embedded-login-hook"
_ECHO_ON = "shell echo on\r"


@pytest.fixture(autouse=True)
def _own_transports():
    """The emergency registry holds this test's transports alone, not one another file left."""
    _live_console_transports.clear()
    yield
    _live_console_transports.clear()


class _Stdin:
    def isatty(self) -> bool:
        return True

    def fileno(self) -> int:
        return 0


@pytest.fixture
def keyboard():
    """The user's terminal: fd 0 on a pty; yields a function that presses keys.

    A login that is cancelled leaves its terminal restore registered for a
    forced exit, which ends the process; here that hook would outlive the
    test, so the hooks are put back as they were.
    """
    import pty

    hooks = len(lifecycle._force_exit_hooks)
    master, slave = pty.openpty()
    saved = os.dup(0)
    os.dup2(slave, 0)
    try:
        with patch.object(interact.sys, "stdin", _Stdin()):
            yield lambda keys: os.write(master, keys)
    finally:
        del lifecycle._force_exit_hooks[hooks:]
        os.dup2(saved, 0)
        for fd in (saved, master, slave):
            os.close(fd)


@pytest.fixture
def hook():
    """Register a function as a session-setup hook; returns the host field naming it."""
    registered: list[str] = []

    def register(fn: "Callable[..., Any]") -> SessionSetup:
        register_session_setup(_HOOK, fn, overwrite=True)
        registered.append(_HOOK)
        return SessionSetup(name=_HOOK)

    yield register
    if registered:
        SESSION_SETUPS.unregister(name=_HOOK)


def _host(term: str, port: int, *, negotiates: float = 0.0, **fields: Any) -> ZephyrHost:
    """A Zephyr host whose telnet port, or console server, is the board at *port*.

    *negotiates* is how long opening a telnet stream takes at the least.
    """
    extra = {"connect_minwait": negotiates, "connect_maxwait": negotiates + 0.1}
    host = ZephyrHost(
        ip="127.0.0.1",
        element=Element(name="board"),
        valid_terms=["telnet", "console"],
        term=term,
        telnet_options=TelnetOptions(
            port=port, echo_negotiation_timeout=0.1, auto_window_resize=True, extra=extra
        ),
        console_options=ConsoleOptions(
            server="srv", port=port, settle=0.05, echo_negotiation_timeout=0.1, extra=extra
        ),
        log=LogMode.QUIET,
        **fields,
    )

    async def console_target() -> TelnetTarget:
        return TelnetTarget("127.0.0.1", port)

    if term == "console":
        host._connections.console_target = console_target  # ty: ignore[invalid-assignment]
    return host


@dataclass
class _Rig:
    host: ZephyrHost
    board: ZephyrBoard
    press: "Callable[[bytes], int]"

    async def until(self, seen: "Callable[[], bool]", what: str) -> None:
        await wait_for_async(seen, 10.0, interval=0.01, on_timeout=lambda: f"never saw {what}")

    async def at_shell(self) -> None:
        """Wait until the board has run the line that turns its echo on."""
        await self.until(lambda: self.board.echo, "the board's echo on")

    async def line_is_free(self) -> None:
        """Nobody holds the line, and otto's next command gets it."""
        await self.until(lambda: not self.board.held, "the line let go")
        assert not _live_console_transports
        result = await self.host.run("kernel version")
        assert result.only.output == "Zephyr version 3.7.2"
        assert self.board.turned_away == 0


@pytest.fixture(params=["telnet", "console"])
def term(request) -> str:
    return request.param


@contextlib.asynccontextmanager
async def _rigged(term: str, press: "Callable[[bytes], int]", **fields: Any) -> AsyncIterator[_Rig]:
    """A host and its board; *fields* go to :func:`_host`."""
    async with zephyr_board() as (port, board):
        host = _host(term, port, **fields)
        try:
            yield _Rig(host, board, press)
        finally:
            board.release.set()
            await host.close()


async def _cancel(task: "asyncio.Task[Any]") -> None:
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


# ---------------------------------------------------------------------------
# The shell
# ---------------------------------------------------------------------------


async def test_login_opens_the_shell_and_bytes_go_both_ways(term, keyboard, capfd):
    async with _rigged(term, keyboard) as rig:
        login = asyncio.create_task(rig.host.login())
        await rig.at_shell()
        assert rig.board.typed == _ECHO_ON, "otto types one line and no other"
        rig.press(b"kernel version\r")
        await rig.until(lambda: "kernel version" in rig.board.lines, "the user's command")
        rig.press(b"\x1d")
        await login
        shown = capfd.readouterr()
        assert rig.board.typed == _ECHO_ON + "kernel version\r", "Ctrl+] types nothing"
        # The prompt the echo line brought up, then the echoed key strokes and the answer.
        assert "~$ kernel version\r\nZephyr version 3.7.2" in shown.out
        assert f"interactive session with board ({term})" in shown.err
        await rig.line_is_free()


async def test_echo_is_on_in_a_login_after_a_run(term, keyboard):
    async with _rigged(term, keyboard) as rig:
        await rig.host.run("kernel version")
        assert rig.board.clients == 1
        login = asyncio.create_task(rig.host.login())
        await rig.at_shell()
        assert rig.board.clients == 2
        assert rig.board.turned_away == 0, "otto's own session let go before the dial"
        rig.press(b"\x1d")
        await login
        await rig.line_is_free()


async def test_no_window_size_is_ever_sent(term, keyboard):
    """Neither at the start nor on a resize, though the lab asks for resizes to be sent."""
    async with _rigged(term, keyboard) as rig:
        login = asyncio.create_task(rig.host.login())
        await rig.at_shell()
        os.kill(os.getpid(), signal.SIGWINCH)
        await asyncio.sleep(0.02)
        rig.press(b"help\r")
        await rig.until(lambda: "help" in rig.board.lines, "the user's command")
        rig.press(b"\x1d")
        await login
        assert rig.board.window_sizes == 0


async def test_a_window_size_the_board_asks_for_is_refused(term, keyboard, monkeypatch):
    """The board gets an answer that says no, and never a size; nothing here watches resizes."""
    loop = asyncio.get_running_loop()
    resized: list[None] = []
    monkeypatch.setattr("sys.stdin", _Stdin())
    async with _rigged(term, keyboard) as rig:
        rig.board.asks_window_size = True
        loop.add_signal_handler(signal.SIGWINCH, resized.append, None)
        try:
            login = asyncio.create_task(rig.host.login())
            await rig.at_shell()
            os.kill(os.getpid(), signal.SIGWINCH)
            await rig.until(lambda: bool(resized), "the resize handler that was there before")
            rig.press(b"\x1d")
            await login
            os.kill(os.getpid(), signal.SIGWINCH)
            await rig.until(lambda: len(resized) == 2, "the same handler after the login")
        finally:
            loop.remove_signal_handler(signal.SIGWINCH)
        assert (rig.board.window_size_refusals, rig.board.window_sizes) == (1, 0)


async def test_the_client_dials_with_the_family_s_options(term, keyboard, monkeypatch):
    from otto.host.console import ConsoleClient
    from otto.host.telnet import TelnetClient

    cls, opening = (ConsoleClient, "open") if term == "console" else (TelnetClient, "connect")
    opened: list[Any] = []
    real = getattr(cls, opening)

    async def spied(self: Any, interactive: bool = False) -> None:
        opened.append((self.options, interactive))
        await real(self, interactive=interactive)

    monkeypatch.setattr(cls, opening, spied)
    async with _rigged(term, keyboard) as rig:
        login = asyncio.create_task(rig.host.login())
        await rig.at_shell()
        rig.press(b"\x1d")
        await login
    ((options, interactive),) = opened
    assert interactive
    assert options.login is False
    if term == "telnet":
        assert options.single_client_console is True


async def test_disconnecting_while_the_board_prints_leaves_the_line_usable(term, keyboard):
    async with _rigged(term, keyboard) as rig:
        rig.board.chatty = True
        login = asyncio.create_task(rig.host.login())
        await rig.at_shell()
        rig.board.chatty = False  # for the next client
        rig.press(b"\x1d")
        await login
        await rig.line_is_free()


# ---------------------------------------------------------------------------
# One line, one caller at a time
# ---------------------------------------------------------------------------


async def test_a_run_in_progress_ends_before_the_login_starts(term, keyboard):
    async with _rigged(term, keyboard) as rig:
        run = asyncio.create_task(rig.host.run("wait"))
        await rig.until(lambda: "wait" in rig.board.lines, "the run on the board")
        login = asyncio.create_task(rig.host.login())
        await asyncio.sleep(0.05)
        assert (rig.board.clients, rig.board.turned_away) == (1, 0)
        rig.board.release.set()
        assert (await run).only.output == "waited"
        await rig.at_shell()
        rig.press(b"\x1d")
        await login


@pytest.mark.parametrize("verb", ["run", "exec", "send", "exists"])
async def test_a_call_made_during_a_login_waits_for_its_end(term, keyboard, verb):
    """``send`` opens the default session, so it waits too: its dial would be turned away."""
    async with _rigged(term, keyboard) as rig:
        login = asyncio.create_task(rig.host.login())
        await rig.at_shell()
        call = asyncio.create_task(getattr(rig.host, verb)("kernel version"))
        await asyncio.sleep(0.05)
        assert not call.done()
        assert rig.board.typed == _ECHO_ON
        rig.press(b"\x1d")
        await login
        await call
        assert (rig.board.clients, rig.board.turned_away) == (2, 0)


@pytest.mark.parametrize("first", ["send", "login"])
async def test_a_session_opening_at_the_same_moment_never_dials_beside_the_login(
    term, keyboard, first
):
    async with _rigged(term, keyboard) as rig:
        calls: "dict[str, Callable[[], Any]]" = {
            "send": lambda: rig.host.send("kernel version\n"),
            "login": rig.host.login,
        }
        order = [first, *(name for name in calls if name != first)]
        tasks = [asyncio.create_task(calls[name]()) for name in order]
        await rig.at_shell()
        rig.press(b"\x1d")
        await asyncio.gather(*tasks)
        assert (rig.board.clients, rig.board.turned_away) == (2, 0)


async def test_an_expect_waits_for_the_login_s_end(term, keyboard):
    async with _rigged(term, keyboard) as rig:
        login = asyncio.create_task(rig.host.login())
        await rig.at_shell()
        expect = asyncio.create_task(rig.host.expect("never printed", timeout=0.1))
        await asyncio.sleep(0.2)
        assert not expect.done()
        rig.press(b"\x1d")
        await login
        with pytest.raises(asyncio.TimeoutError):
            await expect
        assert rig.board.turned_away == 0


@pytest.mark.parametrize("other", ["login", "run"])
@pytest.mark.parametrize("verb", ["put", "get"])
async def test_a_call_made_during_a_transfer_waits_for_its_last_file(
    term, keyboard, tmp_path, verb, other
):
    """A put of two files is many commands, and a get is one for each file."""
    data = bytes(range(80))
    async with _rigged(term, keyboard, filesystem=FatRamFileSystem()) as rig:
        names = ("one", "two")
        if verb == "put":
            for name in names:
                (tmp_path / name).write_bytes(data)
            rig.board.waits_on = "fs write"
            transfer = rig.host.put([tmp_path / name for name in names], Path())
        else:
            rig.board.files = {f"/RAM:/{name}": bytearray(data) for name in names}
            rig.board.waits_on = "fs read"
            transfer = rig.host.get([Path(f"/RAM:/{name}") for name in names], tmp_path)
        moving = asyncio.create_task(transfer)
        await rig.until(
            lambda: any(line.startswith(rig.board.waits_on) for line in rig.board.lines),
            "the transfer on the board",
        )
        call = asyncio.create_task(
            rig.host.login() if other == "login" else rig.host.run("kernel version")
        )
        await asyncio.sleep(0.05)
        rig.board.release.set()
        assert (await moving).is_ok
        if other == "login":
            await rig.at_shell()
            rig.press(b"\x1d")
        await call
        its_line = "shell echo on" if other == "login" else "kernel version"
        where = rig.board.lines.index(its_line)
        assert not [line for line in rig.board.lines[where:] if line.startswith("fs ")]
        assert rig.board.turned_away == 0
        for name in names:
            there, here = rig.board.files[f"/RAM:/{name}"], (tmp_path / name).read_bytes()
            assert bytes(there) == here == data


# ---------------------------------------------------------------------------
# A line somebody else holds
# ---------------------------------------------------------------------------


async def test_a_board_that_closes_at_once_is_an_error_naming_it(term, keyboard):
    async with _rigged(term, keyboard) as rig:
        rig.board.busy = True
        with pytest.raises(ConnectionError, match=r"board: .*ONE client at a time") as raised:
            await rig.host.login()
        assert isinstance(raised.value, ConsoleError) is (term == "console")
        rig.board.busy = False
        rig.board.turned_away = 0
        await rig.line_is_free()


@pytest.mark.parametrize("error", [BrokenPipeError, ConnectionResetError])
async def test_a_first_line_that_cannot_be_written_is_the_same_error(
    term, keyboard, monkeypatch, error
):
    async def broken(*_args: Any, **_kwargs: Any) -> None:
        raise error("the board is gone")

    monkeypatch.setattr(interact, "write_paced", broken)
    async with _rigged(term, keyboard) as rig:
        with pytest.raises(ConnectionError, match=r"board: .*ONE client at a time"):
            await rig.host.login()


async def test_a_hooked_login_the_board_closes_at_once_is_the_same_error(term, keyboard, hook):
    async def fn(session: Any, ctx: Any) -> None:
        raise AssertionError("the hook never runs")

    async with _rigged(term, keyboard, session_setup=hook(fn)) as rig:
        rig.board.busy = True
        with pytest.raises(ConnectionError, match=r"board: .*closed the connection before"):
            await rig.host.login()


async def test_a_board_that_greets_and_then_closes_was_not_busy(term, keyboard):
    """On a console the greeting is read while the line settles, before the login's own reads."""
    async with _rigged(term, keyboard) as rig:
        rig.board.greeting = b"booting\r\n"
        rig.board.hangs_up = True
        await rig.host.login()


async def test_a_hook_that_fails_keeps_its_own_error(term, keyboard, hook):
    async def fn(session: Any, ctx: Any) -> None:
        raise ConnectionRefusedError("some other server")

    async with _rigged(term, keyboard, session_setup=hook(fn)) as rig:
        with pytest.raises(SessionSetupError, match="some other server"):
            await rig.host.login()


class _Hop:
    """A jump that counts its forwards and its closes, in order."""

    def __init__(self, port: int) -> None:
        self.port = port
        self.events: list[str] = []

    async def get_tunnel(self) -> Any:
        raise AssertionError("nothing here needs the tunnel itself")

    async def forward_port(self, dest_host: str, *, dest_port: int) -> int:
        self.events.append("forward")
        return self.port

    def unforward_port(self, dest_host: str, *, dest_port: int) -> None: ...

    def abort(self) -> None: ...

    async def close(self) -> None:
        self.events.append("close")


async def test_a_login_through_a_jump_asks_for_its_forward_after_otto_s_session_closed(keyboard):
    """The close ends the forward otto's session used, so the login needs its own."""
    async with _rigged("telnet", keyboard) as rig:
        hop = _Hop(rig.host.telnet_options.port)
        rig.host._connections._hop = hop
        await rig.host.run("kernel version")
        login = asyncio.create_task(rig.host.login())
        await rig.at_shell()
        assert hop.events == ["forward", "close", "forward"]
        rig.press(b"\x1d")
        await login


async def test_a_board_behind_a_forward_that_closes_at_once_is_the_same_error(keyboard):
    async with _rigged("telnet", keyboard) as rig:
        rig.host._connections._hop = _Hop(rig.host.telnet_options.port)
        rig.board.busy = True
        with pytest.raises(ConnectionError, match=r"board: .*ONE client at a time"):
            await rig.host.login()


async def test_a_board_that_goes_away_after_it_spoke_ends_the_login_normally(term, keyboard):
    async with _rigged(term, keyboard) as rig:
        login = asyncio.create_task(rig.host.login())
        await rig.at_shell()
        rig.press(b"reboot\r")
        await login


# ---------------------------------------------------------------------------
# Cancelled anywhere, the line is free
# ---------------------------------------------------------------------------


async def test_cancelled_while_it_waits_its_turn(term, keyboard):
    async with _rigged(term, keyboard) as rig:
        run = asyncio.create_task(rig.host.run("wait"))
        await rig.until(lambda: "wait" in rig.board.lines, "the run on the board")
        login = asyncio.create_task(rig.host.login())
        await asyncio.sleep(0.05)
        await _cancel(login)
        rig.board.release.set()
        assert (await run).only.output == "waited", "the run was not disturbed"
        assert (await rig.host.run("kernel version")).only.status.is_ok
        assert (rig.board.clients, rig.board.turned_away) == (1, 0)


async def test_cancelled_while_it_closes_a_named_session(keyboard, monkeypatch):
    """The session is let go of, though its close had not begun when the cancellation came."""
    async with _rigged("telnet", keyboard) as rig:
        work = await rig.host.open_session("work")
        close = work.close

        def closing() -> Any:
            login.cancel()
            return close()

        monkeypatch.setattr(work, "close", closing)
        login = asyncio.create_task(rig.host.login())
        with pytest.raises(asyncio.CancelledError):
            await login
        await rig.until(lambda: not rig.board.held, "the line let go")
        assert not _live_console_transports


async def test_an_open_that_ends_as_the_host_closes_leaves_no_client(keyboard, monkeypatch):
    """A named open that finishes just as the sessions are closed is refused, not kept."""
    opened, go_on = asyncio.Event(), asyncio.Event()

    class Locks(dict):
        def clear(self) -> None:  # the last thing the sessions' close does
            super().clear()
            go_on.set()

    async with _rigged("telnet", keyboard) as rig:
        manager = rig.host._session_mgr
        establish = manager._establish_named

        async def held(*args: Any, **kwargs: Any) -> Any:
            handle = await establish(*args, **kwargs)
            opened.set()
            await go_on.wait()
            return handle

        monkeypatch.setattr(manager, "_establish_named", held)
        monkeypatch.setattr(manager, "_named_session_locks", Locks())
        opening = asyncio.create_task(rig.host.open_session("work"))
        await asyncio.wait_for(opened.wait(), 10.0)
        await rig.host.close()
        with pytest.raises(HopTransportTornDownError):
            await opening
        assert not manager._named_sessions
        await rig.until(lambda: not rig.board.held, "the line let go")


async def test_an_open_that_ends_while_a_named_session_closes_is_closed_too(keyboard, monkeypatch):
    """The host closes the session that registered meanwhile, so the line is let go."""
    opened, go_on = asyncio.Event(), asyncio.Event()
    async with _rigged("telnet", keyboard) as rig:
        manager = rig.host._session_mgr
        establish = manager._establish_named

        async def held(*args: Any, **kwargs: Any) -> Any:
            handle = await establish(*args, **kwargs)
            opened.set()
            await go_on.wait()
            return handle

        async def slow_close() -> None:
            go_on.set()
            await rig.until(lambda: "work" in manager._named_sessions, "the new session")

        monkeypatch.setattr(manager, "_establish_named", held)
        opening = asyncio.create_task(rig.host.open_session("work"))
        await asyncio.wait_for(opened.wait(), 10.0)
        manager._named_sessions["old"] = MagicMock(close=slow_close)
        await rig.host.close()
        assert not (await opening).alive
        assert not manager._named_sessions
        await rig.until(lambda: not rig.board.held, "the line let go")


async def test_cancelled_during_the_dial(term, keyboard):
    """The board has taken the client, and the telnet negotiation is still going on."""
    async with _rigged(term, keyboard, negotiates=20.0) as rig:
        login = asyncio.create_task(rig.host.login())
        await rig.until(lambda: rig.board.held, "the client on the board")
        await asyncio.sleep(0.2)
        assert rig.board.typed == "", "the dial has not ended"
        await _cancel(login)
        await rig.until(lambda: not rig.board.held, "the line let go")
        assert not _live_console_transports
        assert not rig.host._line_lock.taken


async def _never(reached: asyncio.Event) -> None:
    reached.set()
    await asyncio.Event().wait()


async def test_cancelled_while_the_console_settles(keyboard, monkeypatch):
    from otto.host.console import ConsoleClient

    reached = asyncio.Event()
    async with _rigged("console", keyboard) as rig:
        with monkeypatch.context() as patched:
            patched.setattr(ConsoleClient, "_settle", lambda _self: _never(reached))
            login = asyncio.create_task(rig.host.login())
            await asyncio.wait_for(reached.wait(), 10.0)
            await _cancel(login)
        await rig.line_is_free()


async def test_cancelled_during_the_bridge(term, keyboard):
    async with _rigged(term, keyboard) as rig:
        login = asyncio.create_task(rig.host.login())
        await rig.at_shell()
        await _cancel(login)
        await rig.line_is_free()


async def test_cancelled_during_the_close(term, keyboard, monkeypatch):
    from otto.host import telnet as telnet_mod

    reached = asyncio.Event()
    async with _rigged(term, keyboard) as rig:
        with monkeypatch.context() as patched:
            patched.setattr(telnet_mod, "_drain_to_quiet", lambda *_a, **_k: _never(reached))
            login = asyncio.create_task(rig.host.login())
            await rig.at_shell()
            rig.press(b"\x1d")
            await asyncio.wait_for(reached.wait(), 10.0)
            await _cancel(login)
        await rig.line_is_free()


# ---------------------------------------------------------------------------
# With a session-setup hook
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("echoes", [False, True], ids=["echo-off", "echo-on"])
async def test_a_hook_runs_first_and_the_user_gets_an_echoing_shell(
    term, keyboard, hook, capfd, tmp_path, monkeypatch, echoes
):
    log = tmp_path / "session.log"
    monkeypatch.setattr(interact, "_session_log_path", lambda: log)
    seen: list[str] = []

    async def fn(session: Any, ctx: Any) -> None:
        for _ in range(2):
            assert not rig.board.echo, "an echoed line would be read as output"
            seen.append((await session.run("kernel version")).only.output)

    async with _rigged(term, keyboard, session_setup=hook(fn)) as rig:
        rig.board.echo = echoes
        login = asyncio.create_task(rig.host.login())
        await rig.until(lambda: "shell echo on" in rig.board.lines, "the login's own line")
        await rig.at_shell()
        assert seen == ["Zephyr version 3.7.2"] * 2
        assert rig.board.typed.endswith(_ECHO_ON)
        assert rig.board.typed.count(_ECHO_ON) == 1
        rig.press(b"kernel version\r")
        await rig.until(lambda: rig.board.lines[-1] == "kernel version", "the user's command")
        rig.press(b"\x1d")
        await login
        for shown in (capfd.readouterr().out, log.read_text()):
            assert "kernel version" in shown
            assert "__OTTO_" not in shown
            assert "command not found" not in shown


@pytest.mark.parametrize("pause", [b"_READY__", b"command not found\r\n"], ids=["marker", "line"])
@pytest.mark.parametrize("release", ["2.7", "3.7"])
async def test_no_part_of_the_probe_s_answer_reaches_the_user(
    term, keyboard, hook, capfd, tmp_path, monkeypatch, release, pause
):
    """However the answer is cut into reads; a 2.7 board follows it with a line of its own."""
    log = tmp_path / "session.log"
    monkeypatch.setattr(interact, "_session_log_path", lambda: log)

    async def fn(session: Any, ctx: Any) -> None:
        assert (await session.run("kernel version")).only.output == "Zephyr version 3.7.2"

    frame = ZephyrInlineRetcodeFrame() if release == "2.7" else ZephyrFrame()
    async with _rigged(term, keyboard, session_setup=hook(fn), command_frame=frame) as rig:
        rig.board.prints_codes = release == "2.7"
        rig.board.pauses_after = pause
        login = asyncio.create_task(rig.host.login())
        await rig.until(lambda: "shell echo on" in rig.board.lines, "the login's own line")
        await rig.at_shell()
        rig.press(b"kernel version\r")
        await rig.until(lambda: rig.board.lines[-1] == "kernel version", "the user's command")
        rig.press(b"\x1d")
        await login
        for shown in (capfd.readouterr().out, log.read_text()):
            assert "kernel version" in shown
            for left in ("__OTTO_", "command not found", "retCode = -8"):
                assert left not in shown


async def test_a_task_the_hook_left_behind_waits_for_the_login_s_end(term, keyboard, hook):
    """The hook's own calls run inside the login's turn; a task that outlives it queues."""
    hook_done = asyncio.Event()
    left: list[asyncio.Task[Any]] = []

    async def fn(session: Any, ctx: Any) -> None:
        async def later() -> Any:
            await hook_done.wait()
            return await rig.host.run("kernel version")

        assert (await asyncio.wait_for(session.run("kernel version"), 5.0)).only.status.is_ok
        left.append(asyncio.create_task(later()))

    async with _rigged(term, keyboard, session_setup=hook(fn)) as rig:
        login = asyncio.create_task(rig.host.login())
        await rig.at_shell()
        hook_done.set()
        await asyncio.sleep(0.05)
        assert not left[0].done()
        assert (rig.board.clients, rig.board.turned_away) == (1, 0)
        rig.press(b"\x1d")
        await login
        assert (await left[0]).only.output == "Zephyr version 3.7.2"
        assert (rig.board.clients, rig.board.turned_away) == (2, 0)


async def test_the_hook_may_not_log_in_to_its_own_host(term, keyboard, hook):
    async def fn(session: Any, ctx: Any) -> None:
        await rig.host.login()

    async with _rigged(term, keyboard, session_setup=hook(fn)) as rig:
        with pytest.raises(SessionSetupError, match=r"called host\.login\(\)"):
            await rig.host.login()
        await rig.until(lambda: not rig.board.held, "the line let go")


# ---------------------------------------------------------------------------
# The options of the call
# ---------------------------------------------------------------------------


async def test_force_on_a_console_says_there_is_nothing_to_reset(keyboard, capfd):
    async with _rigged("console", keyboard) as rig:
        login = asyncio.create_task(rig.host.login(force=True))
        await rig.at_shell()
        rig.press(b"\x1d")
        await login
        assert (
            "[otto] board: this console has no login step; nothing to reset"
            in capfd.readouterr().err
        )
        assert rig.board.typed == _ECHO_ON


@pytest.mark.parametrize("dry_run", [False, True], ids=["live", "dry-run"])
async def test_a_refused_call_dials_nothing(term, keyboard, dry_run):
    limitation = EmbeddedHost.capabilities.user_refusal
    assert limitation is not None
    async with _rigged(term, keyboard) as rig:
        with active_context(dry_run=dry_run):
            with pytest.raises(UnsupportedOptionError) as raised:
                await rig.host.login(user="root")
            if term == "telnet":
                with pytest.raises(ValueError, match="--force applies to console hosts only"):
                    await rig.host.login(force=True)
        assert (raised.value.option, raised.value.reason) == ("user", limitation.reason)
        assert (rig.board.clients, rig.board.turned_away) == (0, 0)
