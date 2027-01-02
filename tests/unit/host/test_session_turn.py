"""One command at a time on a session, whatever the transport (#1901).

Concurrent callers of one session (``host.run`` on the host's default
session, ``run`` on one named session, ``cmd`` on one application) each
wait their turn, in the order they asked, and each gets exactly its own
command's output and status. Driven over a real ``LocalHost`` shell, hostless.

The order is read from the shell itself: each command bumps a shell
variable the session keeps between commands and prints it, so the value a
caller gets back says when its command ran.
"""

import asyncio
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from functools import partial

import pytest
import pytest_asyncio

from otto import AppShell
from otto.host.app_shell import AppShellExitedError
from otto.host.errors import root_run
from otto.host.local_host import LocalHost
from otto.host.product import root_work_results
from otto.host.session_setup import SESSION_SETUPS, SessionSetup, register_session_setup
from otto.utils import wait_for_async
from tests._fixtures.elevation_shell import ElevationSession, ElevationShell, attach
from tests.unit.host.conftest import InFlight, recording_as_user

pytestmark = [pytest.mark.timeout(60)]

_CALLERS = 6

_HOOK = "session-turn-typing-hook"


def _bumping(n: int) -> str:
    """A command that sleeps a little, then prints its caller's tag and the turn it ran in."""
    return f"sleep 0.{n % 3}; __turn=$((${{__turn:-0}} + 1)); echo run{n}:$__turn"


class PyRepl(AppShell):
    """The stock CPython interactive interpreter."""

    launch = "python3 -u -i"
    prompt = re.compile(r">>> \Z")
    quit_cmd = "exit()"


@pytest_asyncio.fixture
async def local_host() -> AsyncIterator[LocalHost]:
    """A :class:`~otto.host.local_host.LocalHost`, closed on teardown."""
    host = LocalHost()
    try:
        yield host
    finally:
        await host.close()


@pytest.mark.asyncio
async def test_concurrent_host_runs_each_get_their_own_output_in_order(
    local_host: LocalHost,
) -> None:
    """``host.run`` gathered on one host: each caller its own output, run in the order asked."""
    outs = await asyncio.gather(*(local_host.run(_bumping(n), timeout=20) for n in range(_CALLERS)))
    got = [(o.only.status.name, o.only.output) for o in outs]
    assert got == [("Success", f"run{n}:{n + 1}") for n in range(_CALLERS)]


@pytest.mark.asyncio
async def test_concurrent_runs_on_one_named_session_each_get_their_own_output(
    local_host: LocalHost,
) -> None:
    """``run`` gathered on one named session: each caller its own output, in the order asked."""
    async with local_host.open_session("turns") as session:
        outs = await asyncio.gather(
            *(session.run(_bumping(n), timeout=20) for n in range(_CALLERS))
        )
    got = [(o.only.status.name, o.only.output) for o in outs]
    assert got == [("Success", f"run{n}:{n + 1}") for n in range(_CALLERS)]


@pytest.mark.asyncio
async def test_concurrent_sequences_on_one_session_are_not_interleaved(
    local_host: LocalHost,
) -> None:
    """A ``run`` of a sequence holds the session for the whole sequence."""
    async with local_host.open_session("turns") as session:
        outs = await asyncio.gather(
            *(session.run([_bumping(n), _bumping(n)], timeout=20) for n in range(3))
        )
    got = [[r.output for r in o] for o in outs]
    assert got == [[f"run{n}:{2 * n + 1}", f"run{n}:{2 * n + 2}"] for n in range(3)]


@pytest.mark.asyncio
async def test_concurrent_app_shell_cmds_each_get_their_own_output(
    local_host: LocalHost,
) -> None:
    """``cmd`` gathered on one application: each caller its own line's output, in order."""
    async with PyRepl(local_host) as py:
        await py.cmd("import time; t = 0")
        outs = await asyncio.gather(
            *(
                py.cmd(f"time.sleep(0.{n % 3}); t += 1; print(f'o{n}:{{t}}')", timeout=20)
                for n in range(_CALLERS)
            )
        )
    assert [o.output for o in outs] == [f"o{n}:{n + 1}" for n in range(_CALLERS)]


@pytest.mark.asyncio
async def test_concurrent_expects_on_one_session_each_read_their_own_match(
    local_host: LocalHost,
) -> None:
    """Two ``expect`` calls gathered on one session: neither raises; each reads one match."""
    async with local_host.open_session("turns") as session:
        await session.send("echo mark-a; sleep 0.2; echo mark-b\n")
        a, b = await asyncio.gather(
            session.expect("mark-a", timeout=20),
            session.expect("mark-b", timeout=20),
        )
    assert a.endswith("mark-a")
    assert b.endswith("mark-b")
    assert "mark-a" not in b


@pytest.mark.asyncio
async def test_a_run_waits_while_another_caller_holds_the_session(
    local_host: LocalHost,
) -> None:
    """A run issued mid-run waits for the first to finish, rather than being refused."""
    async with local_host.open_session("turns") as session:
        first = asyncio.ensure_future(session.run("sleep 0.5; echo first", timeout=20))
        await asyncio.sleep(0.1)
        second = await session.run("echo second", timeout=20)
        assert first.done()
        assert (await first).only.output == "first"
    assert second.only.output == "second"


@pytest.mark.asyncio
async def test_a_run_as_another_user_on_ssh_holds_the_turn_across_the_switch(
    unix_host_ssh, monkeypatch
) -> None:
    """``run(user=...)`` switches, runs and switches back in one turn: no other run lands inside."""
    seq: list[str] = []
    probe = InFlight(seq)
    monkeypatch.setattr(unix_host_ssh, "as_user", recording_as_user(seq))
    monkeypatch.setattr(unix_host_ssh._live_session_mgr(), "run_cmd", probe.run_cmd)
    await asyncio.gather(unix_host_ssh.run("a", user="alice"), unix_host_ssh.run("b"))
    assert seq == ["switch:alice", "cmd:a", "switch:back", "cmd:b"]


@pytest.mark.parametrize(
    "as_root", [partial(root_run, timeout=5.0), root_work_results], ids=["root_run", "root_work"]
)
@pytest.mark.asyncio
async def test_a_root_command_is_elevated_for_the_user_its_own_turn_finds(
    as_root: "Callable[..., Awaitable[object]]", unix_host_ssh, monkeypatch
) -> None:
    """Asked for while another task is root on the session, it runs once that task has left."""
    host = unix_host_ssh
    session = attach(host, ElevationSession(ElevationShell(user="user")))

    @asynccontextmanager
    async def as_user(*, user: str) -> AsyncIterator[None]:
        session.current_user = user
        try:
            yield
        finally:
            session.current_user = "user"

    probe = InFlight(hold=True)
    monkeypatch.setattr(host, "as_user", as_user)
    monkeypatch.setattr(host, "_userland", lambda: None)
    monkeypatch.setattr(host._live_session_mgr(), "run_cmd", probe.run_cmd)
    other = asyncio.ensure_future(host.run("id", user="root"))
    await probe.started.wait()
    assert host.current_user == "root", "the premise: the other task is root now"
    ours = asyncio.ensure_future(as_root(host, "tc qdisc show"))
    await wait_for_async(
        lambda: bool(host._line_lock._lock._waiters),
        timeout=10,
        interval=0.01,
        on_timeout="the root command never waited for its turn",
    )
    probe.release()
    await asyncio.gather(other, ours)
    first, second = probe.seq
    assert first == "cmd:id"
    assert re.fullmatch(r"cmd:SUDO_PROMPT='[^']+' sudo -S tc qdisc show", second)


@pytest.fixture
def hooked() -> "AsyncIterator[SessionSetup]":
    """A session-setup hook that types on the session while it opens."""

    async def hook(session: object, ctx: object) -> None:
        await session.run("export HOOKED=1")  # ty: ignore[unresolved-attribute]

    register_session_setup(_HOOK, hook, overwrite=True)
    yield SessionSetup(name=_HOOK)
    SESSION_SETUPS.unregister(name=_HOOK)


@pytest.mark.asyncio
async def test_a_hook_typing_while_the_default_session_opens_never_waits_on_a_run_s_turn(
    local_host: LocalHost, hooked: SessionSetup
) -> None:
    """The open types under the session's own turn until it is published.

    A ``send`` opens the default session and its hook types on it while a
    gathered ``run`` already holds the default session's turn and waits for
    that open: had the opening session typed under the turn the ``run``
    holds, neither could go on.
    """
    local_host._live_session_mgr()._session_setup = hooked
    sent, ran = await asyncio.wait_for(
        asyncio.gather(local_host.send("true\n"), local_host.run("echo $HOOKED", timeout=20)),
        30,
    )
    assert sent is None
    assert ran.only.output == "1"


@pytest.mark.asyncio
async def test_a_named_session_s_hook_types_while_another_caller_holds_the_host(
    local_host: LocalHost, hooked: SessionSetup
) -> None:
    """A named session opened inside a ``run``'s turn types its hook on its own turn."""
    local_host._live_session_mgr()._session_setup = hooked
    async with local_host.open_session("hooked") as session:
        outs = await asyncio.wait_for(
            asyncio.gather(
                local_host.run("echo $HOOKED", timeout=20),
                session.run("echo $HOOKED", timeout=20),
            ),
            30,
        )
    assert [o.only.output for o in outs] == ["1", "1"]


@pytest.mark.asyncio
async def test_a_line_waiting_for_its_turn_is_refused_once_the_application_left(
    local_host: LocalHost,
) -> None:
    """A line queued behind the application's leave is refused, and types nothing into the shell.

    The refusals of ``cmd`` run inside the turn, so they see the session as
    the turn found it: by then the leave had handed the shell back.
    """
    async with local_host.open_session("app") as session:
        py = PyRepl(session)
        await py.__aenter__()
        held, release = asyncio.Event(), asyncio.Event()

        async def hold() -> None:
            async with session._session._turn.held():
                held.set()
                await release.wait()

        holder = asyncio.ensure_future(hold())
        await held.wait()
        leave = asyncio.ensure_future(py.__aexit__(None, None, None))
        await asyncio.sleep(0.05)
        late = asyncio.ensure_future(py.cmd("print('late')", timeout=20))
        await asyncio.sleep(0.05)
        release.set()
        await holder
        await leave
        with pytest.raises(AppShellExitedError, match="was not sent"):
            await late
        after = await session.run("echo shell", timeout=20)
    assert after.only.output == "shell"
