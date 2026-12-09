"""otto's command frame never reaches a person on a proxied login (#1888).

A user whose login is proxied saw the frame's start and end lines on the
console and in ``console.log`` and ``verbose.log``. Those sinks are fed by a
session manager's ``log_command`` and ``log_output`` at the session's folded
mode, so whatever reaches them under a mode other than ``NEVER`` reaches a
person. Here a default session is opened through a login proxy and every
line given to either sink is checked for otto's marker text.
"""

import pytest

from otto.host.host import run_default_log_mode
from otto.host.login_proxy import Cred
from otto.logger.mode import LogMode
from tests.conformance._vocabulary import OTTO_SENTINEL_PREFIX
from tests.unit.host._sessions import session_manager
from tests.unit.host.test_session import _ImmediateSession, _proxy_connections


@pytest.mark.asyncio
async def test_opening_a_proxied_login_logs_no_frame_text() -> None:
    logged: list[tuple[str, str, LogMode]] = []
    mgr = session_manager(
        connections=_proxy_connections(
            [Cred(login="mysql", password="mysqlpw", proxy="su", via="admin")]
        ),
        name="h",
        session_factory=lambda: _ImmediateSession(prompts=True),
        host_id="h",
        log_command=lambda text, mode: logged.append(("command", text, mode)),
        log_output=lambda text, mode: logged.append(("output", text, mode)),
    )

    await mgr._ensure_session()

    leaked = [
        (sink, text, mode.name)
        for sink, text, mode in logged
        if mode is not LogMode.NEVER and OTTO_SENTINEL_PREFIX in text
    ]
    assert leaked == []
    # What a person needs is still logged, at the run's default mode like any
    # host command: the proxy's own line and su's prompt, and the password is not.
    assert ("command", "su - mysql", run_default_log_mode()) in logged
    assert ("output", "Password:", run_default_log_mode()) in logged
    assert not any("mysqlpw" in text for _sink, text, _mode in logged)


@pytest.mark.asyncio
async def test_switching_to_a_proxy_user_logs_no_frame_text(caplog) -> None:
    import logging
    from unittest.mock import AsyncMock, MagicMock

    from otto.host.element import Element
    from otto.host.session import ShellSession
    from otto.host.unix_host import UnixHost
    from tests.unit.host.test_privilege import _model_io

    host = UnixHost(
        ip="10.0.0.1",
        element=Element(name="box"),
        creds=[
            Cred(login="admin", password="secret"),
            Cred(login="mysql", proxy="su", via="admin"),
        ],
        log=LogMode.NORMAL,
    )
    transport = MagicMock(spec=ShellSession)
    transport.alive = True
    transport.current_user = "admin"
    _model, wrote, reply = _model_io(prompts=False, user="admin")

    async def send(text, **_kw):
        wrote(text)

    transport.send = AsyncMock(side_effect=send)
    transport.expect = AsyncMock(side_effect=lambda *_a, **_k: reply())
    transport._logged_lines = lambda read: read.splitlines()
    host._session_mgr._session = transport

    with caplog.at_level(logging.INFO, logger="otto"):
        await host.switch_user(user="mysql")

    leaked = [r.getMessage() for r in caplog.records if OTTO_SENTINEL_PREFIX in r.getMessage()]
    assert leaked == []
    assert any("su - mysql" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_what_the_shell_says_during_the_probe_is_in_the_failure_and_not_the_frame() -> None:
    """A transition's own message (`su: account is locked`) is kept; the probe it rode with is not.

    The probe is read unlogged, so the shell's message would be lost with it.
    The failure therefore quotes it, without otto's probe text.
    """
    from otto.host.login_proxy import LoginProxyError, run_proxy
    from tests._fixtures.fake_shell import ModelIO, ShellModel, is_resync

    class LockedIO(ModelIO):
        """`su` refuses at once and exits: the outer shell answers, after su's message."""

        async def send(self, text, *, log=LogMode.NORMAL):
            if str(text).startswith("su "):
                self.sent.append((str(text), log))
                return
            await super().send(text, log=log)

        async def expect(self, pattern, timeout=10.0, *, log=LogMode.NORMAL):
            reply = await super().expect(pattern, timeout, log=log)
            if self.sent and is_resync(self.sent[-1][0]):
                return "su: account is locked\r\n" + reply
            return reply

    io = LockedIO(ShellModel(user="admin", challenges=False))
    with pytest.raises(LoginProxyError) as raised:
        await run_proxy(io, Cred(login="mysql", proxy="su"), via=Cred(login="admin"), host_id="h1")
    said = str(raised.value)
    assert "su: account is locked" in said
    assert OTTO_SENTINEL_PREFIX not in said
    assert "__otto_probe" not in said


@pytest.mark.asyncio
async def test_a_named_session_as_user_round_trip_logs_no_frame_text() -> None:
    """``HostSession.as_user`` to a proxy user and back: no switch or undo logs a probe."""
    from unittest.mock import AsyncMock, MagicMock

    from otto.host.session import ShellSession
    from tests.unit.host._sessions import host_session
    from tests.unit.host.test_privilege import _model_io

    shell = MagicMock(spec=ShellSession)
    shell.current_user = "admin"
    _model, wrote, reply = _model_io(prompts=False, user="admin")

    async def send(text, **_kw):
        wrote(text)

    shell.send = AsyncMock(side_effect=send)
    shell.expect = AsyncMock(side_effect=lambda *_a, **_k: reply())
    shell._logged_lines = lambda read: read.splitlines()
    logged: list[tuple[str, str, LogMode]] = []
    hs = host_session(
        "n",
        shell,
        lambda text, mode: logged.append(("command", text, mode)),
        lambda text, mode: logged.append(("output", text, mode)),
        lambda _: None,
        creds=[Cred(login="admin"), Cred(login="mysql", proxy="su", via="admin")],
        host_id="n",
    )

    async with hs.as_user(user="mysql"):
        assert hs.current_user == "mysql"
    assert hs.current_user == "admin"

    leaked = [
        (sink, text)
        for sink, text, mode in logged
        if mode is not LogMode.NEVER and OTTO_SENTINEL_PREFIX in text
    ]
    assert leaked == []
    assert ("command", "su - mysql", run_default_log_mode()) in logged
    assert ("command", "exit", run_default_log_mode()) in logged


def _probe(nonce: str) -> str:
    from otto.host.command_frame import SessionMarkers, shell_prefix
    from otto.host.login_proxy import _identity_probe

    return _identity_probe(
        SessionMarkers.for_session(session_id=nonce),
        shell_prefix(None, shell_history=False),
        "",
        None,
    )


@pytest.mark.parametrize(
    "piece",
    [
        pytest.param(lambda old: old[40:60], id="a-wrapped-piece-of-an-earlier-probe"),
        pytest.param(lambda old: old[old.index("RECOVER") - 4 :][:30], id="a-cr-split-piece"),
        pytest.param(lambda old: "admin@box:~$ " + old[:25], id="prompt-prefixed"),
        pytest.param(lambda old: old[-6:], id="a-short-tail"),
        pytest.param(lambda old: "eval export", id="words-found-whole-in-a-probe"),
    ],
)
def test_no_piece_of_any_probe_is_quoted(piece) -> None:
    from otto.host.login_proxy import _heard

    earlier, latest = _probe("111111111111"), _probe("222222222222")
    read = f"su: Authentication failure\r\n{piece(earlier)}\r\n"
    assert _heard(read, [earlier, latest], None) == ["su: Authentication failure"]


def test_an_echoed_password_is_never_quoted() -> None:
    from pydantic import SecretStr

    from otto.host.login_proxy import _heard

    read = "Password: hunter2-secret\r\nsu: Authentication failure\r\n"
    heard = _heard(read, [_probe("333333333333")], SecretStr("hunter2-secret"))
    assert heard == ["Password: ***", "su: Authentication failure"]
    # A password a tty would echo as ^X cannot be proven scrubbed: nothing is quoted.
    assert _heard(read, [], SecretStr("bad\x07pw")) == []


@pytest.mark.asyncio
async def test_a_failure_never_quotes_the_password_the_switch_echoed() -> None:
    from pydantic import SecretStr

    from otto.host.login_proxy import LoginProxyError, run_proxy
    from tests._fixtures.fake_shell import ModelIO, ShellModel, is_resync

    class EchoingIO(ModelIO):
        """`su` echoes the password it then rejects; the outer shell answers."""

        async def send(self, text, *, log=LogMode.NORMAL):
            if str(text).startswith("su "):
                self.sent.append((str(text), log))
                return
            await super().send(text, log=log)

        async def expect(self, pattern, timeout=10.0, *, log=LogMode.NORMAL):
            reply = await super().expect(pattern, timeout, log=log)
            if self.sent and is_resync(self.sent[-1][0]):
                return "Password: hunter2-secret\r\nsu: Authentication failure\r\n" + reply
            return reply

    io = EchoingIO(ShellModel(user="admin", challenges=False))
    hop = Cred(login="mysql", password=SecretStr("hunter2-secret"), proxy="su")
    with pytest.raises(LoginProxyError) as raised:
        await run_proxy(io, hop, via=Cred(login="admin"), host_id="h1")
    said = str(raised.value)
    assert "su: Authentication failure" in said
    assert "hunter2-secret" not in said


def test_a_message_that_shares_only_words_with_the_probe_is_quoted() -> None:
    """With history suppressed the probe holds the word `command`; su's message is still kept."""
    from otto.host.command_frame import SessionMarkers, shell_prefix
    from otto.host.login_proxy import _heard, _identity_probe

    probe = _identity_probe(
        SessionMarkers.for_session(session_id="4" * 12),
        shell_prefix(None, shell_history=False),
        "",
        None,
    )
    read = "alice@box:~$ -bash: su: command not found\r\n"
    assert _heard(read, [probe], None) == ["alice@box:~$ -bash: su: command not found"]
