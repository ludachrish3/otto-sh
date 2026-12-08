"""Unit tests for entering an application shell: ``async with MyApp(target) as app``.

The target is a session (borrowed: left open) or a host (a session of the
application's own: opened on entry, closed on exit). Entry takes the lock
before anything is typed, then switches the user, then launches; leaving
undoes those steps in reverse, and the block's own exception is the one
that escapes. The sessions are real ``HostSession`` handles over the dialect
fake (``tests/_fixtures/dialect_shell.py``), so the lock, the user switch,
the launch and the leave are the product's own.
"""

import asyncio
import inspect
import logging
import re
from types import MappingProxyType

import pytest
from pydantic import SecretStr

from otto.host import session as session_mod
from otto.host.app_shell import (
    AppShellActiveError,
    AppShellLaunchError,
    AppShellTimeoutError,
)
from otto.host.command_frame import ZephyrFrame
from otto.host.docker_host import DockerContainerHost
from otto.host.errors import UnsupportedOptionError, UntypableCommandError
from otto.host.login_proxy import Cred, LoginProxyError
from otto.host.session import DeclinedSession, identity_fold
from otto.logger.mode import LogMode
from otto.result import CommandNotRunError
from tests._fixtures.dialect_shell import DialectShell, opened_stream_session
from tests.conftest import active_context
from tests.unit.host._sessions import app_session, host_session
from tests.unit.host.test_app_shell import (
    AppShellHost,
    DemoShell,
    _launch_writes,
    _texts,
    _writes,
)

_CREDS = [Cred(login="admin", password="pw"), Cred(login="mysql", proxy="su", via="admin")]
"""The login user and the one user an application here switches to."""


class MysqlShell(DemoShell):
    """A DemoShell whose class declares the user it runs as."""

    user = "mysql"


async def _user_session(**shell_kw):
    """A session as ``admin`` that can switch to ``mysql``: (session, inner, commands, outputs)."""
    kw = {
        "app_launch": "mysql\n",
        "app_prompt": "mysql> ",
        "app_quit": "quit\n",
        "app_dies_on_interrupt": True,
        "user": "admin",
        **shell_kw,
    }
    inner = await opened_stream_session(DialectShell(**kw))
    inner.current_user = "admin"
    commands: list[tuple[str, LogMode]] = []
    outputs: list[tuple[str, LogMode]] = []
    session = host_session(
        "app",
        inner,
        lambda text, mode: commands.append((text, mode)),
        lambda text, mode: outputs.append((text, mode)),
        lambda _name: None,
        creds=_CREDS,
        host_id="h",
    )
    return session, inner, commands, outputs


class _ProtocolHost:
    """A host that is no BaseHost: only ``name`` and ``open_session``."""

    name = "plain"

    def __init__(self, opened):
        self._opened = opened
        self.opened_names: list[str] = []

    async def open_session(self, name, *, terminal=None):
        self.opened_names.append(name)
        return self._opened


def _declined(commands: list[tuple[str, LogMode]]) -> DeclinedSession:
    return DeclinedSession(
        "app",
        lambda text, mode: commands.append((text, mode)),
        lambda _text, _mode: None,
        host_id="h",
        current_user="admin",
        fold_log=identity_fold,
    )


def _su_at(writes: list[str]) -> int:
    return writes.index("su - mysql\n")


# --------------------------------------------------------------------------- #
# construction
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_constructing_an_app_types_nothing_and_takes_no_lock():
    session, inner, _commands, _outputs = await _user_session()
    before = list(_writes(inner))
    on_session = MysqlShell(session, args=["-u", "x"], env={"A": "1"}, timeout=5.0)
    host = AppShellHost(session)
    on_host = MysqlShell(host)
    assert _writes(inner) == before
    assert inner._app_shell is None
    assert host.opened_names == []
    assert on_session.session is session
    with pytest.raises(RuntimeError, match="MysqlShell has no session yet"):
        _ = on_host.session


@pytest.mark.asyncio
async def test_a_wrong_target_is_refused_at_construction():
    session, _inner, _commands, _outputs = await _user_session()
    with pytest.raises(TypeError, match="not on str"):
        DemoShell("app")
    opening = AppShellHost(session).open_session("s")
    with pytest.raises(TypeError, match=r"await host\.open_session\(\.\.\.\) first"):
        DemoShell(opening)
    # Closed by the refusal: no "never awaited" warning follows it.
    coro = getattr(opening, "_coro", opening)
    assert inspect.getcoroutinestate(coro) == inspect.CORO_CLOSED


@pytest.mark.asyncio
@pytest.mark.parametrize("closes", [False, True], ids=["no-close", "close"])
async def test_a_host_whose_open_session_returns_another_type_is_refused_at_entry(closes):
    class _NotASession:
        def __init__(self) -> None:
            self.closed = False

        async def close(self) -> None:
            self.closed = True

    opened = _NotASession() if closes else "a live session"
    host = _ProtocolHost(opened)
    shell = DemoShell(host)
    kind = type(opened).__name__
    with pytest.raises(TypeError, match=f"returned {kind}, not a HostSession"):
        async with shell:
            pytest.fail("the body must not run")
    assert len(host.opened_names) == 1
    if closes:
        assert opened.closed


# --------------------------------------------------------------------------- #
# the target: borrowed session, host
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_a_session_target_is_borrowed_and_left_open():
    session, inner = (await app_session())[:2]
    async with DemoShell(session) as shell:
        assert shell.session is session
        assert inner._app_shell is shell
    assert inner._app_shell is None
    assert inner.alive
    assert ("close", None) not in session.calls
    assert (await session.run("echo one")).only.output == "bash:echo one"


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["clean", "block raises", "launch fails"])
async def test_a_host_target_gets_its_own_session_closed_at_the_end(outcome):
    shell_kw = (
        {"app_launch": None, "replies": {"mysql": ("bash: mysql: command not found", 127)}}
        if outcome == "launch fails"
        else {}
    )
    shell = DialectShell(
        **{
            "app_launch": "mysql\n",
            "app_prompt": "mysql> ",
            "app_quit": "quit\n",
            "app_dies_on_interrupt": True,
            **shell_kw,
        }
    )
    session = (await app_session(shell))[0]
    host = AppShellHost(session)

    async def enter() -> None:
        async with DemoShell(host) as app:
            assert app.session is session
            if outcome == "block raises":
                raise RuntimeError("the block failed")

    if outcome == "clean":
        await enter()
    elif outcome == "block raises":
        with pytest.raises(RuntimeError, match="the block failed"):
            await enter()
    else:
        with pytest.raises(AppShellLaunchError):
            await enter()
    (name,) = host.opened_names
    assert re.fullmatch(r"__appshell_demoshell_[0-9a-f]{6}__", name)
    assert session.calls[-1] == ("close", None)
    assert session._session._app_shell is None


@pytest.mark.asyncio
async def test_a_protocol_only_host_is_a_target():
    session, inner, _commands, _outputs = await _user_session()
    host = _ProtocolHost(session)
    async with DemoShell(host) as shell:
        assert shell.session is session
    assert len(host.opened_names) == 1
    assert len(_launch_writes(_writes(inner))) == 1
    assert not inner.alive  # closed: the session was the application's own


_PER_SESSION = re.compile(r"__OTTO_[0-9a-f]+_[A-Z]+__|__appshell_[a-z]+_[0-9a-f]{6}__")
"""What differs between two sessions of one input: their markers and a session's own name."""


def _seen(log: list[tuple[str, LogMode]]) -> list[str]:
    """The logged lines with every per-session marker and session name removed."""
    return [_PER_SESSION.sub("<session>", text) for text in _texts(log)]


def _replying_shell() -> DialectShell:
    return DialectShell(
        app_launch="mysql\n",
        app_prompt="mysql> ",
        app_quit="quit\n",
        app_dies_on_interrupt=True,
        app_replies={"SELECT 1\n": "1\n"},
    )


class _FreshHost:
    """A host that opens a new session, under the name it is asked for, at each call."""

    name = "fresh"

    def __init__(self) -> None:
        self.commands: list[tuple[str, LogMode]] = []
        self.outputs: list[tuple[str, LogMode]] = []
        self.opened_names: list[str] = []

    async def open_session(self, name, *, terminal=None):
        self.opened_names.append(name)
        session, _inner, commands, outputs = await app_session(_replying_shell(), name=name)
        self.commands, self.outputs = commands, outputs
        return session


async def _one_run(kind: str) -> tuple[str, list[str], list[str]]:
    if kind == "session":
        session, _inner, commands, outputs = await app_session(_replying_shell())
        async with DemoShell(session) as app:
            result = await app.cmd("SELECT 1")
    else:
        host = _FreshHost()
        async with DemoShell(host) as app:
            result = await app.cmd("SELECT 1")
        assert _PER_SESSION.fullmatch(host.opened_names[0])
        commands, outputs = host.commands, host.outputs
    return result.output, _seen(commands), _seen(outputs)


@pytest.mark.asyncio
async def test_the_same_input_behaves_the_same_on_a_session_and_on_a_host():
    on_session = await _one_run("session")
    assert on_session[0] == "1"
    assert await _one_run("host") == on_session


# --------------------------------------------------------------------------- #
# the user, on a borrowed session
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_the_class_user_is_honoured_and_undone():
    session, inner, _commands, _outputs = await _user_session()
    async with MysqlShell(session):
        assert session.current_user == "mysql"
    writes = _writes(inner)
    (launch_at,) = _launch_writes(writes)
    quit_at = writes.index("quit\n")
    assert _su_at(writes) < launch_at < quit_at < writes.index("exit\n")
    assert session.current_user == "admin"
    assert inner._app_shell is None


@pytest.mark.asyncio
async def test_the_constructor_s_user_wins():
    class NobodyShell(DemoShell):
        user = "nobody"

    session, inner, _commands, _outputs = await _user_session()
    async with NobodyShell(session, user="mysql"):
        assert session.current_user == "mysql"
    assert "su - nobody\n" not in _writes(inner)
    assert session.current_user == "admin"


@pytest.mark.asyncio
async def test_no_switch_is_typed_when_the_session_is_already_that_user():
    session, inner, _commands, _outputs = await _user_session()
    async with DemoShell(session, user="admin"):
        pass
    writes = _writes(inner)
    assert not [w for w in writes if w.startswith("su ")]
    assert "exit\n" not in writes
    assert session.current_user == "admin"


@pytest.mark.asyncio
async def test_the_user_is_undone_when_the_launch_fails():
    session, inner, _commands, _outputs = await _user_session(
        app_launch=None, replies={"mysql": ("bash: mysql: command not found", 127)}
    )
    with pytest.raises(AppShellLaunchError, match="status 127"):
        async with MysqlShell(session):
            pytest.fail("the body must not run")
    assert "exit\n" in _writes(inner)
    assert session.current_user == "admin"
    assert inner._app_shell is None


@pytest.mark.asyncio
async def test_the_user_is_undone_when_the_launch_times_out():
    session, inner, _commands, _outputs = await _user_session(app_prompt="wrong> ")
    with pytest.raises(AppShellTimeoutError):
        async with MysqlShell(session):
            pytest.fail("the body must not run")
    writes = _writes(inner)
    assert writes.index("\x03") < writes.index("exit\n")
    assert session.current_user == "admin"
    assert inner._app_shell is None


@pytest.mark.asyncio
async def test_the_user_is_undone_when_the_block_raises():
    session, inner, _commands, _outputs = await _user_session()
    with pytest.raises(RuntimeError, match="the block failed"):
        async with MysqlShell(session):
            raise RuntimeError("the block failed")
    writes = _writes(inner)
    assert writes.index("quit\n") < writes.index("exit\n")
    assert session.current_user == "admin"
    assert inner._app_shell is None


@pytest.mark.asyncio
async def test_the_user_is_undone_when_the_block_is_cancelled():
    session, inner, _commands, _outputs = await _user_session()
    inside = asyncio.Event()

    async def enter() -> None:
        async with MysqlShell(session):
            inside.set()
            await asyncio.Event().wait()

    task = asyncio.create_task(enter())
    await inside.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    writes = _writes(inner)
    assert writes.index("quit\n") < writes.index("exit\n")
    assert session.current_user == "admin"
    assert inner._app_shell is None


@pytest.mark.asyncio
async def test_the_user_is_undone_after_an_interrupt_leave():
    # No reply is scripted for the line: the cmd times out and the leave interrupts.
    session, inner, _commands, _outputs = await _user_session()
    with pytest.raises(AppShellTimeoutError):
        async with MysqlShell(session) as app:
            await app.cmd("SELECT 1")
    writes = _writes(inner)
    assert "quit\n" not in writes
    assert writes.index("\x03") < writes.index("exit\n")
    assert session.current_user == "admin"
    assert inner.alive
    assert inner._app_shell is None


@pytest.mark.asyncio
async def test_a_dead_session_has_nothing_to_undo():
    session, inner, _commands, _outputs = await _user_session()

    async def enter() -> None:
        async with MysqlShell(session) as app:
            inner.lose_transport()
            await app.cmd("show")

    with pytest.raises(asyncio.IncompleteReadError):
        await enter()
    assert not inner.alive
    # Nothing typed after the line: no interrupt, no quit, no undo.
    assert _writes(inner)[-1] == "show\n"
    assert inner._app_shell is None


@pytest.mark.asyncio
async def test_a_failing_undo_does_not_replace_the_block_s_error(monkeypatch, caplog):
    async def failing_undo(*_a, **_k):
        raise LoginProxyError("the undo failed")

    monkeypatch.setattr(session_mod, "run_undo", failing_undo)
    session, inner, _commands, _outputs = await _user_session()
    with (
        caplog.at_level(logging.WARNING, logger="otto.host.connections"),
        pytest.raises(RuntimeError, match="the block failed"),
    ):
        async with MysqlShell(session):
            raise RuntimeError("the block failed")
    assert any(
        "MysqlShell: app-shell user undo teardown failed" in r.message for r in caplog.records
    )
    assert inner._app_shell is None


@pytest.mark.asyncio
async def test_a_failing_session_close_does_not_replace_the_block_s_error(caplog):
    session = (await app_session())[0]

    async def failing_close() -> None:
        raise ConnectionResetError("the close failed")

    session.close = failing_close
    host = AppShellHost(session)
    with (
        caplog.at_level(logging.WARNING, logger="otto.host.connections"),
        pytest.raises(RuntimeError, match="the block failed"),
    ):
        async with DemoShell(host):
            raise RuntimeError("the block failed")
    assert any(
        "recording-host: app-shell session close teardown failed" in r.message
        for r in caplog.records
    )


# --------------------------------------------------------------------------- #
# nesting, a host's own session, one entry
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
@pytest.mark.parametrize("user", [None, "mysql"], ids=["no-user", "user"])
async def test_nesting_is_refused_before_anything_is_typed(user):
    session, inner, _commands, _outputs = await _user_session()
    async with DemoShell(session) as first:
        before = list(_writes(inner))
        with pytest.raises(AppShellActiveError, match="DemoShell"):
            async with DemoShell(session, user=user):
                pytest.fail("the body must not run")
        assert _writes(inner) == before
        assert inner._app_shell is first
        assert session.current_user == "admin"
    assert inner._app_shell is None


@pytest.mark.asyncio
async def test_a_host_target_switches_user_on_its_own_session_without_an_undo():
    session, inner, _commands, _outputs = await _user_session()
    host = _ProtocolHost(session)
    async with MysqlShell(host):
        assert session.current_user == "mysql"
    writes = _writes(inner)
    (launch_at,) = _launch_writes(writes)
    assert _su_at(writes) < launch_at < writes.index("quit\n")
    assert "exit\n" not in writes
    assert not inner.alive


class _RecordingHost(_ProtocolHost):
    """A host recording the keywords each ``open_session`` was called with."""

    def __init__(self, opened):
        super().__init__(opened)
        self.keywords: list[dict] = []

    async def open_session(self, name, **keywords):
        self.keywords.append(keywords)
        return await super().open_session(name)


class _ContainerLikeHost(_RecordingHost):
    """A host that chooses a session's user when it opens it, as a container does."""

    capabilities = DockerContainerHost.capabilities


@pytest.mark.asyncio
async def test_a_host_that_picks_the_user_at_open_opens_the_app_session_as_it_and_types_no_su():
    session, inner, _commands, _outputs = await _user_session()
    inner.current_user = "mysql"  # what a session opened as mysql reports
    host = _ContainerLikeHost(session)
    async with MysqlShell(host):
        assert session.current_user == "mysql"
    assert host.keywords == [{"user": "mysql"}]
    writes = _writes(inner)
    assert "su - mysql\n" not in writes
    assert len(_launch_writes(writes)) == 1


@pytest.mark.asyncio
async def test_any_other_host_opens_the_app_session_without_a_user_and_switches_it():
    session, inner, _commands, _outputs = await _user_session()
    host = _RecordingHost(session)
    async with MysqlShell(host):
        assert session.current_user == "mysql"
    assert host.keywords == [{}]
    assert _su_at(_writes(inner)) >= 0


@pytest.mark.asyncio
async def test_a_host_that_picks_the_user_at_open_gets_no_user_when_the_app_names_none():
    session, _inner, _commands, _outputs = await _user_session()
    host = _ContainerLikeHost(session)
    async with DemoShell(host):
        pass
    assert host.keywords == [{}]


@pytest.mark.asyncio
async def test_an_app_is_entered_once():
    session, inner, _commands, _outputs = await _user_session()
    after_block = DemoShell(session)
    async with after_block:
        pass
    with pytest.raises(RuntimeError, match="already entered once; construct another DemoShell"):
        async with after_block:
            pytest.fail("the body must not run")

    inside = DemoShell(session)
    async with inside:
        before = list(_writes(inner))
        with pytest.raises(RuntimeError, match="already entered once"):
            async with inside:
                pytest.fail("the body must not run")
        assert _writes(inner) == before
        assert inner._app_shell is inside
    assert inner._app_shell is None

    timed_out = await _user_session(app_prompt="wrong> ")
    failed = DemoShell(timed_out[0])
    with pytest.raises(AppShellTimeoutError):
        async with failed:
            pytest.fail("the body must not run")
    with pytest.raises(RuntimeError, match="already entered once"):
        async with failed:
            pytest.fail("the body must not run")


class _UntypableShell(MysqlShell):
    launch = "my\x03sql"


@pytest.mark.asyncio
@pytest.mark.parametrize("refusal", ["untypable line", "bad timeout"])
async def test_a_refused_launch_line_types_no_user_switch(refusal):
    session, inner, _commands, _outputs = await _user_session()
    before = list(_writes(inner))
    if refusal == "untypable line":
        app, raised = _UntypableShell(session), UntypableCommandError
    else:
        app, raised = MysqlShell(session, timeout=-1.0), ValueError
    with pytest.raises(raised):
        async with app:
            pytest.fail("the body must not run")
    assert _writes(inner) == before
    assert inner._app_shell is None
    assert session.current_user == "admin"


@pytest.mark.asyncio
async def test_a_refusal_for_missing_credentials_names_the_application():
    session = (await app_session())[0]  # a session with no credentials
    with pytest.raises(NotImplementedError, match=r"^MysqlShell\(user='mysql'\): as_user "):
        async with MysqlShell(session):
            pytest.fail("the body must not run")
    assert session._session._app_shell is None


# --------------------------------------------------------------------------- #
# dry run
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["session", "host"])
async def test_a_dry_run_entry_announces_the_launch_and_raises_as_before(kind):
    commands: list[tuple[str, LogMode]] = []
    declined = _declined(commands)
    target = declined if kind == "session" else _ProtocolHost(declined)
    with active_context(dry_run=True), pytest.raises(CommandNotRunError):
        async with DemoShell(target):
            pytest.fail("the body must not run")
    assert "[DRY RUN] send('mysql\\n')" in _texts(commands)
    assert declined._session._app_shell is None


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["session", "host"])
async def test_a_dry_run_entry_with_a_user_names_the_application(kind):
    commands: list[tuple[str, LogMode]] = []
    declined = _declined(commands)
    target = declined if kind == "session" else _ProtocolHost(declined)
    with (
        active_context(dry_run=True),
        pytest.raises(CommandNotRunError, match=r"^MysqlShell\(user='mysql'\): "),
    ):
        async with MysqlShell(target):
            pytest.fail("the body must not run")
    assert "[DRY RUN] send('mysql\\n')" not in _texts(commands)
    assert declined._session._app_shell is None


# --------------------------------------------------------------------------- #
# a failing leave
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_the_block_s_error_is_not_replaced_by_a_failing_leave(monkeypatch, caplog):
    async def dying_exit(self):
        raise ConnectionResetError("quit went to a dead transport")

    monkeypatch.setattr(DemoShell, "_exit", dying_exit)
    session, inner, _commands, _outputs = await _user_session()
    with (
        caplog.at_level(logging.WARNING, logger="otto.host.connections"),
        pytest.raises(RuntimeError, match="app wedged"),
    ):
        async with DemoShell(session):
            raise RuntimeError("app wedged")
    assert any("DemoShell: app-shell exit teardown failed" in r.message for r in caplog.records)
    assert inner._app_shell is None


@pytest.mark.asyncio
async def test_a_failing_leave_on_the_clean_path_is_loud(monkeypatch):
    async def dying_exit(self):
        raise ConnectionResetError("quit went nowhere")

    monkeypatch.setattr(DemoShell, "_exit", dying_exit)
    session, inner, _commands, _outputs = await _user_session()
    with pytest.raises(ConnectionResetError, match="quit went nowhere"):
        async with DemoShell(session):
            pass
    assert inner._app_shell is None


# --------------------------------------------------------------------------- #
# the launch line: environment, application, arguments
# --------------------------------------------------------------------------- #
class _ArgEnvShell(DemoShell):
    """A DemoShell whose class declares arguments and an environment."""

    args = ("--batch",)
    env = MappingProxyType({"A": "1", "B": "2"})


@pytest.mark.asyncio
async def test_instance_args_follow_the_class_s():
    built = "A=1 B=2 mysql --batch 'a b'"
    session, inner, _commands, _outputs = await _user_session(app_launch=built + "\n")
    async with _ArgEnvShell(session, args=["a b"]):
        pass
    assert len(_launch_writes(_writes(inner), built)) == 1


@pytest.mark.asyncio
async def test_instance_env_is_merged_over_the_class_s():
    built = "A=1 B='x y' C=3 mysql --batch"
    session, inner, _commands, _outputs = await _user_session(app_launch=built + "\n")
    async with _ArgEnvShell(session, env={"B": "x y", "C": "3"}):
        pass
    assert len(_launch_writes(_writes(inner), built)) == 1


@pytest.mark.asyncio
async def test_the_class_attributes_are_not_mutated():
    built = "A=1 B=9 mysql --batch -x"
    session, _inner, _commands, _outputs = await _user_session(app_launch=built + "\n")
    async with _ArgEnvShell(session, args=["-x"], env={"B": "9"}):
        pass
    assert _ArgEnvShell.args == ("--batch",)
    assert dict(_ArgEnvShell.env) == {"A": "1", "B": "2"}
    assert DemoShell.args == ()
    assert dict(DemoShell.env) == {}


@pytest.mark.asyncio
async def test_a_secret_env_value_is_refused_at_construction():
    class SecretClassShell(DemoShell):
        env = MappingProxyType({"PW": SecretStr("p")})

    session, inner, _commands, _outputs = await _user_session()
    before = list(_writes(inner))
    with pytest.raises(TypeError, match="secret values are not supported yet"):
        DemoShell(session, env={"PW": SecretStr("p")})
    with pytest.raises(TypeError, match="secret values are not supported yet"):
        SecretClassShell(session)
    assert _writes(inner) == before
    assert inner._app_shell is None


async def _zephyr_user_session():
    """A session as ``admin`` on a Zephyr console, able to switch to ``mysql``."""
    inner = await opened_stream_session(DialectShell(user="admin"))
    await inner.send("python3\n")
    await inner.enter_frame(frame=ZephyrFrame())
    inner.current_user = "admin"
    session = host_session(
        "app",
        inner,
        lambda _text, _mode: None,
        lambda _text, _mode: None,
        lambda _name: None,
        creds=_CREDS,
        host_id="h",
    )
    return session, inner


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["session", "host"])
async def test_a_refused_line_types_nothing_and_holds_nothing(kind):
    session, inner = await _zephyr_user_session()
    before = list(_writes(inner))
    target = session if kind == "session" else _ProtocolHost(session)
    with pytest.raises(UnsupportedOptionError, match=r"^ZephyrFrame: env= "):
        async with MysqlShell(target, env={"A": "1"}):
            pytest.fail("the body must not run")
    assert _writes(inner) == before
    assert inner._app_shell is None
    assert session.current_user == "admin"
    if kind == "session":
        assert (await session.run("version")).only.output == "zephyr:version"
    else:
        assert not inner.alive  # the application's own session, closed


@pytest.mark.asyncio
@pytest.mark.parametrize("dry", [False, True], ids=["live", "dry"])
async def test_a_dry_run_on_a_zephyr_host_refuses_env_as_a_live_run_does(dry):
    commands: list[tuple[str, LogMode]] = []
    if dry:
        target = DeclinedSession(
            "app",
            lambda text, mode: commands.append((text, mode)),
            lambda _text, _mode: None,
            host_id="h",
            current_user="admin",
            fold_log=identity_fold,
            command_frame=ZephyrFrame(),
        )
    else:
        target = (await _zephyr_user_session())[0]
    with (
        active_context(dry_run=dry),
        pytest.raises(UnsupportedOptionError, match=r"^ZephyrFrame: env= "),
    ):
        async with DemoShell(target, env={"A": "1"}):
            pytest.fail("the body must not run")
    assert not [text for text in _texts(commands) if text.startswith("[DRY RUN] send")]
    assert target._session._app_shell is None


@pytest.mark.asyncio
async def test_the_launch_error_and_the_log_show_the_built_line():
    built = "A='x y' mysql --batch 'a b'"
    session, _inner, commands, _outputs = await _user_session(
        app_launch=None, replies={built: ("bash: mysql: command not found", 127)}
    )
    with pytest.raises(AppShellLaunchError) as caught:
        async with DemoShell(session, args=["--batch", "a b"], env={"A": "x y"}):
            pytest.fail("the body must not run")
    assert caught.value.launch == built
    assert f"launch {built!r} ended with status 127" in str(caught.value)
    assert any(built in text for text in _texts(commands))


@pytest.mark.asyncio
async def test_a_dry_run_announces_the_built_line():
    commands: list[tuple[str, LogMode]] = []
    with active_context(dry_run=True), pytest.raises(CommandNotRunError):
        async with DemoShell(_declined(commands), args=["a b"]):
            pytest.fail("the body must not run")
    assert "[DRY RUN] send(\"mysql 'a b'\\n\")" in _texts(commands)


# --------------------------------------------------------------------------- #
# cmd() outside the block
# --------------------------------------------------------------------------- #
_OUTSIDE = r"^DemoShell is not inside its async with block"


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["session", "host"])
async def test_a_cmd_before_entry_is_refused_and_types_nothing(kind):
    session, inner, _commands, _outputs = await _user_session()
    target = session if kind == "session" else AppShellHost(session)
    app = DemoShell(target)
    before = list(_writes(inner))
    with pytest.raises(RuntimeError, match=_OUTSIDE):
        await app.cmd("SELECT 1")
    assert _writes(inner) == before
    assert inner._app_shell is None


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["session", "host"])
async def test_a_cmd_after_a_block_whose_end_is_unknown_is_refused_and_types_nothing(kind):
    # No reply is scripted for the line: the cmd times out, the leave
    # interrupts, and the application's status stays unknown.
    session, inner, _commands, _outputs = await _user_session()
    target = session if kind == "session" else AppShellHost(session)
    app = DemoShell(target)
    with pytest.raises(AppShellTimeoutError):
        async with app:
            await app.cmd("SELECT 1")
    assert app.exit_status is None
    before = list(_writes(inner))
    with pytest.raises(RuntimeError, match=_OUTSIDE):
        await app.cmd("SELECT 2")
    assert _writes(inner) == before


@pytest.mark.asyncio
async def test_a_cmd_while_another_application_holds_the_session_is_refused():
    session, inner, _commands, _outputs = await _user_session()
    first = DemoShell(session)  # never entered: the session is another's
    async with DemoShell(session) as second:
        before = list(_writes(inner))
        with pytest.raises(RuntimeError, match=_OUTSIDE):
            await first.cmd("SELECT 1")
        assert _writes(inner) == before
        assert inner._app_shell is second


class _StrEnvShell(DemoShell):
    env = "prod"  # a name collision: not a mapping


@pytest.mark.asyncio
async def test_a_class_env_that_is_not_a_mapping_is_refused_by_name():
    session, inner, _commands, _outputs = await _user_session()
    before = list(_writes(inner))
    with pytest.raises(
        TypeError, match=r"^_StrEnvShell\.env is a str; env must be a mapping of names to values"
    ):
        _StrEnvShell(session)
    with pytest.raises(
        TypeError,
        match=r"^DemoShell\(env=\.\.\.\) is a list; env must be a mapping of names to values",
    ):
        DemoShell(session, env=["A=1"])  # type: ignore[arg-type]
    assert _writes(inner) == before
