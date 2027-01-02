"""When the session of an ``as_user()`` block ends, the rest of the block is refused.

The next session would be the login's, so a command of the block would run as the login and
nothing would say so. Driven over the real session read loop; a session is marked dead as a
stop that could not confirm the shell leaves it.
"""

import asyncio
import contextlib
import contextvars
from collections.abc import Awaitable, Callable, Iterator
from typing import Any

import pytest
from pydantic import SecretStr

from otto.host.element import Element
from otto.host.elevated_transfer import transfer_elevation
from otto.host.errors import SwitchedSessionEndedError
from otto.host.local_host import LocalHost
from otto.host.login_proxy import LOGIN_PROXIES, register_login_proxy, run_undo
from otto.host.options import ConsoleOptions
from otto.host.session_setup import SESSION_SETUPS, SessionSetup, register_session_setup
from otto.host.unix_host import UnixHost
from otto.lifecycle import compensate, undone_after
from otto.logger.mode import LogMode
from otto.models.base import Cred
from otto.result import CommandResult
from otto.utils import Status, wait_for_async
from tests._fixtures.elevation_shell import ElevationSession, ElevationShell, attach, attach_next
from tests.unit.host._sessions import host_session

ACCOUNTS = {"alice": "w", "bob": "b", "root": "r"}
CREDS = [Cred(login=who, password=word) for who, word in {"admin": "a", **ACCOUNTS}.items()]
REFUSED = r"'alice'.*enter it again"


def _host(term: str = "ssh", name: str = "box") -> UnixHost:
    console = (
        {"valid_terms": [term], "console_options": ConsoleOptions(server="s1", port=4001)}
        if term == "console"
        else {}
    )
    return UnixHost(
        ip="10.0.0.1",
        element=Element(name=name),
        creds=CREDS,
        term=term,
        log=LogMode.QUIET,
        **console,
    )


class _EndsOn(ElevationSession):
    """A session that ends with the command *last*, as a command does whose stop is not answered."""

    def __init__(self, last: str) -> None:
        super().__init__(ElevationShell(accounts=ACCOUNTS))
        self._last = last

    async def run_cmd(self, *, cmd: str, **options: Any) -> Any:
        done = await super().run_cmd(cmd=cmd, **options)
        if cmd == self._last:
            self._alive = False
        return done


def _sessions(host: Any, first: "ElevationSession | None" = None) -> "list[ElevationSession]":
    """Give *host* its default session and the one it opens next; return both."""
    first = attach(host, first or ElevationSession(ElevationShell(accounts=ACCOUNTS)))
    host._live_session_mgr()._baseline_user = "admin"  # what opening the session records
    return [first, attach_next(host, ElevationSession(ElevationShell(accounts=ACCOUNTS)))]


_CALLS: "dict[str, Callable[[Any], Awaitable[object]]]" = {
    "run": lambda host: host.run("id -un"),
    "run-as-bob": lambda host: host.run("id -un", user="bob"),
    "run-sudo": lambda host: host.run("id -un", sudo=True),
    "exec": lambda host: host.exec("id -un"),
    "exec-as-bob": lambda host: host.exec("id -un", user="bob"),
    "exec-sudo": lambda host: host.exec("id -un", sudo=True),
    "send": lambda host: host.send("id -un\n"),
    "expect": lambda host: host.expect("admin"),
    "switch_user": lambda host: host.switch_user(user="bob"),
    "elevated-transfer": transfer_elevation,
    "soft-reboot": lambda host: host.reboot(),
    "shutdown": lambda host: host.shutdown(),
}


@pytest.mark.parametrize("call", _CALLS)
@pytest.mark.parametrize("term", ["ssh", "telnet", "console"])
@pytest.mark.asyncio
async def test_every_further_call_of_the_block_is_refused(term: str, call: str) -> None:
    host = _host(term)
    ended, fresh = _sessions(host)
    async with host.as_user(user="alice"):
        assert (await host.run("id -un")).only.output == "alice"
        ended._alive = False
        typed = list(ended.shell.writes)
        for _ in range(2):
            with pytest.raises(SwitchedSessionEndedError, match=f"^box: .*{REFUSED}"):
                await _CALLS[call](host)
    assert ended.shell.writes == typed, "nothing more is typed, by the leave neither"
    assert fresh.shell.writes == [], "and no session was opened for the refused calls"
    assert (await host.run("id -un")).only.output == "admin"
    assert host._live_session_mgr()._live_default_session() is fresh


@pytest.mark.asyncio
async def test_the_local_host_refuses_too() -> None:
    host = LocalHost()
    ended, fresh = _sessions(host)
    async with host.as_user(user="alice", password="w"):
        ended._alive = False
        for call in ("run", "exec", "send"):
            with pytest.raises(SwitchedSessionEndedError, match=REFUSED):
                await _CALLS[call](host)
    assert fresh.shell.writes == []


@pytest.mark.parametrize(
    ("term", "verb"), [("ssh", "run"), ("console", "run"), ("console", "exec")]
)
@pytest.mark.asyncio
async def test_the_call_that_ended_the_session_keeps_its_result(term: str, verb: str) -> None:
    """An ``exec`` on ssh is not typed into the session of the block, so it cannot end it."""
    host = _host(term)
    _sessions(host, _EndsOn("id -un"))
    async with host.as_user(user="alice"):
        done = await getattr(host, verb)("id -un")
        assert getattr(done, "only", done).output == "alice"
        with pytest.raises(SwitchedSessionEndedError, match=REFUSED):
            await getattr(host, verb)("id -un")


@pytest.mark.asyncio
async def test_a_list_of_commands_stops_where_the_session_ended() -> None:
    """``run(user=...)`` is a block of its own, and its second command must not be the login's."""
    host = _host()
    _, fresh = _sessions(host, _EndsOn("make"))
    with pytest.raises(SwitchedSessionEndedError, match=REFUSED):
        await host.run(["make", "rm -r work"], user="alice")
    assert fresh.shell.writes == []
    assert (await host.run("id -un")).only.output == "admin", "its block is over"


@pytest.mark.parametrize("call", ["run", "send", "expect"])
@pytest.mark.asyncio
async def test_a_session_that_ends_while_the_device_is_made_ready_is_not_replaced(
    call: str, monkeypatch
) -> None:
    """A host class's own preparation can wait, after the call was let in."""
    host = _host()
    ended, fresh = _sessions(host)

    async def prepare() -> None:
        ended._alive = False

    async with host.as_user(user="alice"):
        monkeypatch.setattr(host, "_prepare_live_session", prepare)
        with pytest.raises(SwitchedSessionEndedError, match=REFUSED):
            await _CALLS[call](host)
    assert fresh.shell.writes == []


@pytest.mark.asyncio
async def test_an_outer_block_is_refused_after_the_inner_one_is_left() -> None:
    host = _host()
    ended, fresh = _sessions(host)
    async with host.as_user(user="bob"):
        async with host.as_user(user="alice"):
            ended._alive = False
            with pytest.raises(SwitchedSessionEndedError, match="'alice'"):
                await host.run("id -un")
        with pytest.raises(SwitchedSessionEndedError, match="'bob'"):
            await host.run("id -un")
        with pytest.raises(SwitchedSessionEndedError, match="'bob'"):
            async with host.as_user(user="alice"):
                raise AssertionError("a block was entered in a refused one")
    assert fresh.shell.writes == []
    async with host.as_user(user="alice"):
        assert (await host.run("id -un")).only.output == "alice"
    assert (await host.run("id -un")).only.output == "admin"


@pytest.mark.asyncio
async def test_an_error_of_the_body_is_the_one_that_is_raised() -> None:
    host = _host()
    ended, _ = _sessions(host)

    async def body() -> None:
        async with host.as_user(user="alice"):
            ended._alive = False
            raise ValueError("the body's")

    with pytest.raises(ValueError, match="the body's"):
        await body()
    assert (await host.run("id -un")).only.output == "admin"


@pytest.mark.parametrize("dropped", ["rebuilt", "closed"])
@pytest.mark.asyncio
async def test_a_dropped_connection_ends_the_block_too(dropped: str) -> None:
    """A restarted device gets a new session manager, which must know of the block."""
    host = _host()
    _sessions(host)
    async with host.as_user(user="alice"):
        if dropped == "rebuilt":
            host.rebuild_connections()
        else:
            await host.close()
        for verb in ("run", "exec"):
            with pytest.raises(SwitchedSessionEndedError, match=REFUSED):
                await _CALLS[verb](host)


@pytest.mark.asyncio
async def test_a_reboot_inside_the_block_still_sees_the_host_come_back(monkeypatch) -> None:
    """Whether the shell answers again is otto's own question, asked as the login."""
    host = _host()
    _sessions(host)
    asked: list[str] = []

    async def waits(result: Any, *_: Any) -> Any:
        attach_next(host, ElevationSession(ElevationShell()))
        asked.append((await host.run("id -un")).only.output)
        return result

    monkeypatch.setattr(host, "_wait_for_reboot", waits)
    async with host.as_user(user="root"):
        assert (await host.reboot(wait=True)).is_ok
        assert asked == ["admin"]
        with pytest.raises(SwitchedSessionEndedError, match="'root'"):
            await host.run("id -un")
    assert (await host.run("id -un")).only.output == "admin"


@pytest.mark.parametrize("ending", ["returned", "raised", "cancelled"])
@pytest.mark.asyncio
async def test_an_undo_of_otto_s_still_runs_in_the_block(ending: str) -> None:
    """It puts something back on the host, so it runs, as the login; the body's calls do not."""
    host = _host()
    ended, fresh = _sessions(host)
    who: list[str] = []

    async def undo() -> None:
        who.append((await host.run("id -un")).only.output)

    async def block() -> None:
        async with host.as_user(user="alice"), undone_after(undo, what="a change on the host"):
            ended._alive = False
            with pytest.raises(SwitchedSessionEndedError, match=REFUSED):
                await host.run("id -un")
            if ending == "raised":
                raise ValueError("the body's")
            if ending == "cancelled":
                raise asyncio.CancelledError

    how = {
        "raised": pytest.raises(ValueError, match="the body"),
        "cancelled": pytest.raises(asyncio.CancelledError),
    }
    with how.get(ending, contextlib.nullcontext()):
        await block()
    assert who == ["admin"]
    assert host._live_session_mgr()._live_default_session() is fresh


@pytest.mark.asyncio
async def test_an_exec_of_an_undo_runs_as_the_login(monkeypatch) -> None:
    """The dead session still names the block's user, whom ``current_user`` does not."""
    host = _host()
    ended, _ = _sessions(host)
    asked: list[str | None] = []

    async def exec_(*_args: object, user: str | None = None, **_kw: object) -> CommandResult:
        asked.append(user)
        return CommandResult(status=Status.Success, command="true", retcode=0)

    monkeypatch.setattr(host._live_session_mgr(), "exec_pooled", exec_)
    async with host.as_user(user="alice"), undone_after(lambda: host.exec("true"), what="undo"):
        ended._alive = False
    assert asked == [None]


class _EndsWithExit(ElevationSession):
    """A session whose connection is lost as the inner ``exit`` of a switch back is typed."""

    async def write_transport(self, data: "str | SecretStr") -> None:
        await super().write_transport(data)
        if data == "exit\n":
            self._alive = False


@pytest.mark.parametrize("lost", ["with the exit", "after its proof"])
@pytest.mark.asyncio
async def test_a_switch_back_types_nothing_into_the_next_session(lost: str, monkeypatch) -> None:
    """Two hops, two ``exit`` lines: the second one would end the login's new shell."""
    host = _host()
    host.creds = [*CREDS[:2], Cred(login="root", password="r", proxy="su", via="alice")]
    kind = _EndsWithExit if lost == "with the exit" else ElevationSession
    ended, fresh = _sessions(host, kind(ElevationShell(accounts=ACCOUNTS)))

    async def undone(*args: Any) -> None:
        await run_undo(*args)
        ended._alive = False

    monkeypatch.setattr("otto.host.login_proxy.run_undo", undone)
    async with host.as_user(user="root"):
        pass
    assert ended.shell.writes_of("exit") == 1
    assert fresh.shell.writes == []
    assert (await host.run("id -un")).only.output == "admin"


@pytest.mark.asyncio
async def test_the_later_lines_of_a_proxy_s_own_undo_reach_no_other_session() -> None:
    async def undo(io: Any, _ctx: object) -> None:
        await io.send("exit\n")
        await io.send("rm -r work\n")

    register_login_proxy("two-lines", LOGIN_PROXIES.get("su").fn, undo=undo, prompt="[Pp]assword")
    try:
        host = _host()
        host.creds = [CREDS[0], Cred(login="root", password="r", proxy="two-lines")]
        ended, fresh = _sessions(host, _EndsWithExit(ElevationShell(accounts=ACCOUNTS)))
        async with host.as_user(user="root"):
            pass
    finally:
        LOGIN_PROXIES.unregister(name="two-lines")
    assert ended.shell.writes_of("exit") == 1
    assert fresh.shell.writes == []


@pytest.mark.asyncio
async def test_a_switch_back_that_waited_for_the_line_sees_the_new_manager() -> None:
    """The connections were rebuilt while another task held the line."""
    host = _host()
    ended, fresh = _sessions(host)
    block = host.as_user(user="root")
    await block.__aenter__()
    async with host._default_line_turn():
        # A context without the turn, or the task would count as its holder's.
        leaves = contextvars.Context().run(asyncio.create_task, block.__aexit__(None, None, None))
        await wait_for_async(
            lambda: bool(host._line_lock._lock._waiters),
            5,
            interval=0,
            on_timeout="no waiter",
        )
        host.rebuild_connections()
        attach_next(host, fresh)
    await leaves
    assert ended.shell.writes_of("exit") == 0
    assert fresh.shell.writes == []
    assert (await host.run("id -un")).only.output == "admin"


@pytest.mark.asyncio
async def test_after_an_undo_the_block_is_still_refused() -> None:
    """The session that the undo opened is the login's."""
    host = _host()
    ended, _ = _sessions(host)
    async with host.as_user(user="alice"):
        ended._alive = False
        await compensate(host.run("id -un"), what="an undo")
        with pytest.raises(SwitchedSessionEndedError, match=REFUSED):
            await host.run("id -un")


@pytest.mark.asyncio
async def test_a_block_that_an_undo_opened_is_refused_as_any_other() -> None:
    """The undo began first: its own ``run(user=...)`` must not go on as the login."""
    host = _host()
    _, fresh = _sessions(host, _EndsOn("make"))
    with pytest.raises(SwitchedSessionEndedError, match="'root'"):
        await compensate(host.run(["make", "rm -r work"], user="root"), what="an undo")
    assert fresh.shell.writes == []


@pytest.mark.asyncio
async def test_an_undo_switches_user_and_back_in_its_own_session() -> None:
    host = _host()
    ended, fresh = _sessions(host)
    async with host.as_user(user="alice"):
        ended._alive = False
        done = await compensate(host.run("id -un", user="root"), what="an undo")
        assert done.only.output == "root"

        async def undo() -> None:
            async with host.as_user(user="root"):
                assert host._ambient_user() == "root", "an exec there runs as root too"

        await compensate(undo(), what="an undo")
        assert fresh.alive
        assert fresh.shell.user == "admin"


class _Hooked(ElevationSession):
    """A session whose handshake after the hook is over at once."""

    async def enter_frame(self, **_: Any) -> None: ...


@pytest.fixture
def hooked() -> "Iterator[Callable[[UnixHost, Callable[[], Awaitable[None]]], None]]":
    """Have the next session of a host run a ``session_setup`` hook."""

    hooks: list[Callable[[], Awaitable[None]]] = []

    async def fn(_session: object, _ctx: object) -> None:
        await hooks[-1]()

    def install(host: UnixHost, hook: "Callable[[], Awaitable[None]]") -> None:
        hooks.append(hook)
        host._live_session_mgr()._session_setup = SessionSetup(name="ends")
        attach_next(host, _Hooked(ElevationShell(accounts=ACCOUNTS)))

    register_session_setup("ends", fn, overwrite=True)
    yield install
    SESSION_SETUPS.unregister(name="ends")


@pytest.mark.parametrize("by", ["undo", "returning undo", "hook"])
@pytest.mark.asyncio
async def test_a_task_that_outlives_an_undo_is_refused(by: str, hooked) -> None:
    host = _host()
    ended, _ = _sessions(host)
    over = asyncio.Event()
    left: list[asyncio.Task[Any]] = []

    async def later() -> Any:
        await over.wait()
        return await host.run("id -un")

    if by == "returning undo":
        over.set()  # the task runs on as the undo returns, before ``compensate`` does

    async def leaves_a_task() -> None:
        left.append(asyncio.create_task(later()))

    if by == "hook":
        hooked(host, leaves_a_task)
    async with host.as_user(user="alice"):
        ended._alive = False
        await compensate(
            host.run("id -un") if by == "hook" else leaves_a_task(), what="a change on the host"
        )
        over.set()
        [task] = left
        with pytest.raises(SwitchedSessionEndedError, match=REFUSED):
            await task


@pytest.mark.asyncio
async def test_a_setup_hook_under_an_undo_is_the_user_s_on_another_host(hooked) -> None:
    host, other = _host(), _host(name="other")
    _sessions(host)
    ended, fresh = _sessions(other)
    said: list[BaseException] = []

    async def hook() -> None:
        try:
            await other.run("id -un")
        except SwitchedSessionEndedError as exc:
            said.append(exc)

    hooked(host, hook)
    async with other.as_user(user="alice"):
        ended._alive = False
        host._live_session_mgr()._session._alive = False
        await compensate(host.run("id -un"), what="an undo")
    assert len(said) == 1
    assert fresh.shell.writes == []


@pytest.mark.asyncio
async def test_after_switch_user_a_new_session_is_the_login_s() -> None:
    """There is no block to leave, so nothing is refused."""
    host = _host()
    ended, _ = _sessions(host)
    await host.switch_user(user="alice")
    ended._alive = False
    assert (await host.run("id -un")).only.output == "admin"


@pytest.mark.asyncio
async def test_a_named_session_never_opens_again() -> None:
    session = ElevationSession(ElevationShell(accounts=ACCOUNTS))
    named = host_session(
        "n", session, lambda *_: None, lambda *_: None, lambda _: None, creds=CREDS, host_id="box"
    )
    async with named.as_user(user="alice"):
        session._alive = False
        typed = list(session.shell.writes)
        with pytest.raises(RuntimeError, match="session is not alive"):
            await named.run("id -un")
    assert session.shell.writes == typed
