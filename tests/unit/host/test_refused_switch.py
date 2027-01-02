"""After a refused or cancelled user switch the session names the user from before, or is ended.

``su`` is refused while it waits for a password: the account has none declared, or the one
it has was asked for again. Driven over the real session read loop, against a shell whose
``su`` prompts, obeys or ignores Ctrl+C, and reads whatever is typed at its prompt as a
password (:class:`~tests._fixtures.elevation_shell.ElevationShell`).
"""

import asyncio
from collections.abc import Awaitable, Callable, Iterator
from contextlib import AbstractAsyncContextManager
from dataclasses import replace

import pytest
from pydantic import SecretStr

from otto.host.command_frame import BashFrame
from otto.host.element import Element
from otto.host.login_proxy import LOGIN_PROXIES, LoginProxyError, register_login_proxy
from otto.host.options import ConsoleOptions
from otto.host.secret_wire import reveal
from otto.host.session import _INTERRUPT as INTERRUPT
from otto.host.unix_host import UnixHost
from otto.host.userland import SUDO_FORM_SHELL
from otto.invocation import RunPolicy, install_policy, reset_binding
from otto.logger.mode import LogMode
from otto.models.base import Cred
from tests._fixtures.clock import stepped_loop_clock
from tests._fixtures.elevation_shell import ElevationSession, ElevationShell, attach, attach_next
from tests.unit.host._sessions import host_session

WRONG = "not-the-password"


def _host(term: str = "ssh", creds: "list[Cred] | None" = None) -> UnixHost:
    console = (
        {"valid_terms": [term], "console_options": ConsoleOptions(server="s1", port=4001)}
        if term == "console"
        else {}
    )
    return UnixHost(
        ip="10.0.0.1",
        element=Element(name="box"),
        creds=creds or [Cred(login="admin", password="a")],
        term=term,
        log=LogMode.QUIET,
        **console,
    )


async def _run(host: UnixHost, password: "str | None") -> None:
    await host.run("id -un", user="root")


async def _exec(host: UnixHost, password: "str | None") -> None:
    await host.exec("id -un", user="root")


async def _switch_user(host: UnixHost, password: "str | None") -> None:
    await host.switch_user(user="root", password=password)


async def _as_user(host: UnixHost, password: "str | None") -> None:
    async with host.as_user(user="root", password=password):
        raise AssertionError("the switch was not refused")


_ENTRIES = [_run, _switch_user, _as_user]


@pytest.mark.parametrize("password", [None, WRONG], ids=["no-password", "asked-again"])
@pytest.mark.parametrize(
    ("term", "entry"),
    [
        *((term, entry) for term in ("ssh", "telnet", "console") for entry in _ENTRIES),
        ("console", _exec),
    ],
)
@pytest.mark.asyncio
async def test_the_next_call_answers_as_the_login(
    term: str, entry: "Callable[[UnixHost, str | None], Awaitable[None]]", password: "str | None"
) -> None:
    root = [Cred(login="root", password=password)] if password else []
    host = _host(term, [Cred(login="admin", password="a"), *root])
    shell = ElevationShell(accounts={"root": "right"}, asks_again=True)
    session = attach(host, ElevationSession(shell))
    with pytest.raises(LoginProxyError, match="again after one was" if password else "has none"):
        await entry(host, password)
    assert shell.becoming is None, "su still has the terminal"
    # A su that asks again may still read one probe of the switch's own, as it did before.
    assert shell.tried.count(WRONG) == (1 if password else 0), "the password went out once"
    assert password or not shell.tried, "nothing was typed at a prompt otto does not answer"
    assert (await host.run("id -un", timeout=5)).only.output == "admin"
    assert host.current_user == "admin"
    assert host._live_session_mgr()._live_default_session() is session, "the same session"


@pytest.mark.asyncio
async def test_a_named_session_answers_as_the_login_too() -> None:
    shell = ElevationShell(accounts={"root": "right"})
    session = ElevationSession(shell)
    named = host_session(
        "n", session, lambda *_: None, lambda *_: None, lambda _: None, creds=[], host_id="box"
    )
    with pytest.raises(LoginProxyError, match="has none"):
        await named.switch_user(user="root")
    assert (await named.run("id -un", timeout=5)).only.output == "admin"


async def _ended(host: UnixHost, session: ElevationSession, error: str) -> None:
    """The refused switch to root raises *error* and ends *session*; the next call answers as the
    login in a new one."""
    fresh = attach_next(host, ElevationSession(ElevationShell()))
    with pytest.raises(LoginProxyError, match=error):
        await host.switch_user(user="root")
    assert not session.alive
    assert (await host.run("id -un", timeout=5)).only.output == "admin"
    assert host.current_user == "admin"
    assert host._live_session_mgr()._live_default_session() is fresh


@pytest.mark.asyncio
async def test_a_refusal_in_the_middle_of_a_chain_ends_the_session() -> None:
    """``root`` through ``alice``: her switch took, root's did not, and the shell is hers.

    Nothing is undone, so no ``exit`` and no password is typed after the refusal.
    """
    creds = [
        Cred(login="admin", password="a"),
        Cred(login="alice", password="alices", proxy="su", via="admin"),
        Cred(login="root", proxy="su", via="alice"),
    ]
    host = _host(creds=creds)
    shell = ElevationShell(accounts={"alice": "alices", "root": "right"})
    session = attach(host, ElevationSession(shell))
    await _ended(host, session, "'root' asked for a password")
    assert "exit\n" not in shell.writes
    assert shell.writes_of("alices") == 1


@pytest.mark.asyncio
async def test_a_su_that_ignores_the_interrupt_is_left_all_the_same() -> None:
    """It reads otto's first probe as a password, refuses it and exits; a later probe answers."""
    host = _host()
    shell = ElevationShell(accounts={"root": "right"}, ignores_interrupt=True)
    attach(host, ElevationSession(shell))
    with pytest.raises(LoginProxyError, match="has none"):
        await host.run("id -un", user="root")
    assert len(shell.tried) == 1
    assert (await host.run("id -un", timeout=5)).only.output == "admin"


@pytest.mark.parametrize("mistyped", ["alice", "root"])
@pytest.mark.asyncio
async def test_a_proxy_that_is_not_registered_types_nothing_and_keeps_the_session(
    mistyped: str,
) -> None:
    """Wherever in the ``via`` chain it is, and on a host with no ``id`` too."""
    proxies = {"alice": "su", "root": "su", mistyped: "sudo-sush"}
    creds = [
        Cred(login="admin", password="a"),
        Cred(login="alice", password="alices", proxy=proxies["alice"], via="admin"),
        Cred(login="root", password="right", proxy=proxies["root"], via="alice"),
    ]
    host = _host(creds=creds)
    shell = ElevationShell(accounts={"alice": "alices", "root": "right"})
    shell.names_user = False
    session = attach(host, ElevationSession(shell))
    with pytest.raises(LoginProxyError, match=f"failed becoming '{mistyped}' via .*'sudo-sush'"):
        await host.switch_user(user="root")
    assert shell.writes == []
    assert session.alive


@pytest.mark.asyncio
async def test_a_shell_that_does_not_come_back_ends_the_session(monkeypatch) -> None:
    monkeypatch.setattr("otto.host.session._RECOVERY_TIMEOUT", 0.2)
    monkeypatch.setattr("otto.host.session._RECOVERY_PROBE_TIMEOUT", 0.1)
    host = _host()
    session = attach(
        host, ElevationSession(ElevationShell(accounts={"root": "right"}, wedged=True))
    )
    await _ended(host, session, "has none")


@pytest.mark.asyncio
async def test_a_shell_that_names_no_one_ends_the_session() -> None:
    """A host with no ``id``: whose shell it is cannot be known."""
    host = _host()
    shell = ElevationShell(accounts={"root": "right"})
    shell.names_user = False
    session = attach(host, ElevationSession(shell))
    await _ended(host, session, "has none")


@pytest.mark.asyncio
async def test_a_proxy_that_landed_on_another_account_ends_the_session() -> None:
    """Nothing but otto's probes is typed into that account's shell."""

    async def lands_on_alice(io, _ctx) -> None:
        await io.send("su - alice\n")
        await io.expect("Password:")
        await io.send("alices\n", log=LogMode.NEVER)

    register_login_proxy("lands-on-alice", lands_on_alice)
    try:
        creds = [Cred(login="admin", password="a"), Cred(login="root", proxy="lands-on-alice")]
        host = _host(creds=creds)
        shell = ElevationShell(accounts={"alice": "alices"})
        session = attach(host, ElevationSession(shell))
        await _ended(host, session, "answered as 'alice', not 'root'")
    finally:
        LOGIN_PROXIES.unregister(name="lands-on-alice")
    assert "exit\n" not in shell.writes
    assert shell.writes_of("alices") == 1


@pytest.mark.asyncio
async def test_a_session_whose_user_is_not_known_is_ended() -> None:
    """Nothing can be proved there: an empty answer is not the empty login's name."""
    host = _host()
    shell = ElevationShell(accounts={"root": "right"})
    shell.names_user = False
    session = attach(host, ElevationSession(shell))
    session.current_user = ""
    await _ended(host, session, "has none")


class _ProofBlocks(ElevationSession):
    """A session where the write of an identity proof after Ctrl+C never returns."""

    def __init__(self, shell: ElevationShell) -> None:
        super().__init__(shell)
        self.interrupted = False
        self.blocked = asyncio.Event()

    async def write_transport(self, data: "str | SecretStr") -> None:
        if self.interrupted and "id -un" in str(data):
            self.blocked.set()
            await asyncio.Event().wait()
        self.interrupted = self.interrupted or data == INTERRUPT
        await super().write_transport(data)


@pytest.mark.asyncio
async def test_an_identity_proof_that_cannot_be_written_ends_the_session() -> None:
    """At the stop's bound, and the caller gets the refusal."""
    host = _host()
    session = _ProofBlocks(ElevationShell(accounts={"root": "right"}))
    attach(host, session)
    fresh = attach_next(host, ElevationSession(ElevationShell()))
    with stepped_loop_clock() as clock:
        switch = asyncio.create_task(host.switch_user(user="root"))
        await asyncio.wait_for(session.blocked.wait(), 5)
        clock.advance()
        with pytest.raises(LoginProxyError, match="has none"):
            await asyncio.wait_for(switch, 5)
    assert not session.alive
    assert (await host.run("id -un", timeout=5)).only.output == "admin"
    assert host._live_session_mgr()._live_default_session() is fresh


class _InterruptFails(ElevationSession):
    """A session whose write of Ctrl+C raises."""

    async def write_transport(self, data: "str | SecretStr") -> None:
        if data == INTERRUPT:
            raise OSError("scripted: the write failed")
        await super().write_transport(data)


@pytest.mark.asyncio
async def test_an_error_of_the_interrupt_does_not_replace_the_refusal() -> None:
    host = _host()
    session = attach(host, _InterruptFails(ElevationShell(accounts={"root": "right"})))
    await _ended(host, session, "has none")


class _CancelsOn(ElevationSession):
    """A session that cancels *caller* as it types one of *lines*: a cancel at that very step."""

    def __init__(self, *lines: str) -> None:
        super().__init__(ElevationShell(accounts={"root": "right"}))
        self._lines = lines
        self.caller: "asyncio.Task[None] | None" = None

    async def write_transport(self, data: "str | SecretStr") -> None:
        await super().write_transport(data)
        if reveal(data) in self._lines:
            assert self.caller is not None
            self.caller.cancel()


async def _cancelled(session: _CancelsOn, call: "Awaitable[None]") -> None:
    session.caller = asyncio.ensure_future(call)
    with pytest.raises(asyncio.CancelledError):
        await session.caller


SU = "su - root\n"
RIGHT = [Cred(login="admin", password="a"), Cred(login="root", password="right")]


@pytest.mark.parametrize("cancelled_on", [(SU,), (SU, INTERRUPT)], ids=["once", "twice"])
@pytest.mark.parametrize(
    ("term", "entry"),
    [*(("ssh", entry) for entry in _ENTRIES), ("console", _exec)],
)
@pytest.mark.asyncio
async def test_after_a_cancel_at_the_prompt_the_next_call_answers_as_the_login(
    term: str,
    entry: "Callable[[UnixHost, str | None], Awaitable[None]]",
    cancelled_on: "tuple[str, ...]",
) -> None:
    host = _host(term, RIGHT)
    session = _CancelsOn(*cancelled_on)
    attach(host, session)
    await _cancelled(session, entry(host, None))
    assert session.shell.becoming is None, "su still has the terminal"
    assert session.shell.tried == [], "nothing was typed at its prompt"
    assert (await host.run("id -un", timeout=5)).only.output == "admin"
    assert host._live_session_mgr()._live_default_session() is session, "the same session"


@pytest.mark.asyncio
async def test_a_named_session_is_usable_after_a_cancel_at_the_prompt_too() -> None:
    session = _CancelsOn(SU)
    named = host_session(
        "n", session, lambda *_: None, lambda *_: None, lambda _: None, creds=RIGHT, host_id="box"
    )
    await _cancelled(session, named.switch_user(user="root"))
    assert (await named.run("id -un", timeout=5)).only.output == "admin"


@pytest.mark.asyncio
async def test_a_cancel_after_the_password_ends_the_session() -> None:
    """The shell is root's by then, and it must not be taken for the login's."""
    host = _host(creds=RIGHT)
    session = _CancelsOn("right\n")
    attach(host, session)
    fresh = attach_next(host, ElevationSession(ElevationShell()))
    await _cancelled(session, host.switch_user(user="root"))
    assert not session.alive
    assert (await host.run("id -un", timeout=5)).only.output == "admin"
    assert host._live_session_mgr()._live_default_session() is fresh


@pytest.mark.asyncio
async def test_a_cancel_during_the_stop_after_a_refusal_goes_on_once_it_is_done() -> None:
    host = _host()
    session = _CancelsOn(INTERRUPT)
    attach(host, session)
    await _cancelled(session, host.switch_user(user="root"))
    assert (await host.run("id -un", timeout=5)).only.output == "admin"
    assert host._live_session_mgr()._live_default_session() is session


@pytest.mark.asyncio
async def test_a_cancel_during_the_identity_proof_ends_the_session_and_goes_on() -> None:
    session = ElevationSession(ElevationShell())

    async def cancelled() -> bool:
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await session._leave_refused_switch(cancelled)
    assert not session.alive


@pytest.mark.asyncio
async def test_a_console_exec_switches_again_once_the_switched_session_is_dead() -> None:
    """The new session is the login's: ``exec(user="alice")`` must not run as the login there."""
    host = _host("console", [Cred(login="admin", password="a"), Cred(login="alice", password="w")])
    session = attach(host, ElevationSession(ElevationShell(accounts={"alice": "w"})))
    attach_next(host, ElevationSession(ElevationShell(accounts={"alice": "w"})))
    await host.switch_user(user="alice")
    assert (await host.exec("id -un", user="alice")).output == "alice"
    session._alive = False  # as a stop that failed leaves it
    assert (await host.exec("id -un", user="alice")).output == "alice"
    assert host.current_user == "admin"


@pytest.mark.asyncio
async def test_a_switch_after_the_switched_session_died_starts_from_the_login() -> None:
    """So its undo expects the login's shell, which is what it lands in, not alice's."""
    creds = [Cred(login=login, password=login[0]) for login in ("admin", "alice", "bob")]
    host = _host(creds=creds)
    session = attach(host, ElevationSession(ElevationShell(accounts={"alice": "a"})))
    attach_next(host, ElevationSession(ElevationShell(accounts={"bob": "b"})))
    await host.switch_user(user="alice")
    session._alive = False  # as a stop that failed leaves it
    assert (await host.run("id -un", user="bob")).only.output == "bob"
    assert (await host.run("id -un")).only.output == "admin"


@pytest.mark.asyncio
async def test_sudo_after_a_refused_switch_gets_the_login_s_password() -> None:
    """As alice, a refused switch to root ends the session; the next one is admin's."""
    host = _host(creds=[Cred(login="admin", password="a"), Cred(login="alice", password="w")])
    host._userland()._resolved = {"elevation": "sudo", "sudo_form": SUDO_FORM_SHELL}
    attach(host, _InterruptFails(ElevationShell(accounts={"alice": "w", "root": "right"})))
    fresh = ElevationShell(password="a")
    attach_next(host, ElevationSession(fresh))
    await host.switch_user(user="alice")
    with pytest.raises(LoginProxyError, match="has none"):
        await host.switch_user(user="root")
    assert (await host.run("whoami", sudo=True, timeout=5)).only.is_ok
    assert (fresh.writes_of("a"), fresh.writes_of("w")) == (1, 0)


@pytest.fixture(params=["stalls", "fails"])
def undo_proxy(request) -> "Iterator[str]":
    """A proxy that switches as ``su`` does, and whose own undo never returns, or raises."""

    async def undo(_io, _ctx) -> None:
        if request.param == "fails":
            raise OSError("scripted: the undo failed")
        await asyncio.Event().wait()

    register_login_proxy("su-odd-undo", LOGIN_PROXIES.get("su").fn, undo=undo, prompt="[Pp]assword")
    try:
        yield "su-odd-undo"
    finally:
        LOGIN_PROXIES.unregister(name="su-odd-undo")


async def _left(block: "AbstractAsyncContextManager[object]") -> None:
    """Leave *block* with a cancel, whose undo gets no time to wait for anything."""

    async def cancelled() -> None:
        async with block:
            raise asyncio.CancelledError

    binding = install_policy(RunPolicy(teardown_deadline=0))
    try:
        with pytest.raises(asyncio.CancelledError):
            await cancelled()
    finally:
        reset_binding(binding)


@pytest.mark.asyncio
async def test_a_switch_that_cannot_be_undone_ends_the_session(undo_proxy: str) -> None:
    """The shell is still root's, so no later call may take it for the login's."""
    host = _host(creds=[RIGHT[0], replace(RIGHT[1], proxy=undo_proxy)])
    session = attach(host, ElevationSession(ElevationShell(accounts={"root": "right"})))
    host._live_session_mgr()._baseline_user = "admin"  # what opening the session records
    fresh = attach_next(host, ElevationSession(ElevationShell()))
    await _left(host.as_user(user="root"))
    assert session.shell.user == "root", "the premise"
    assert not session.alive
    assert host._ambient_user() is None, "no exec runs as root either"
    assert (await host.run("id -un", timeout=5)).only.output == "admin"
    assert host._live_session_mgr()._live_default_session() is fresh


@pytest.mark.asyncio
async def test_a_proxy_s_undo_is_not_called_for_a_session_that_ended(undo_proxy: str) -> None:
    """It can wait or fail before it types, and there is nothing to undo."""
    host = _host(creds=[RIGHT[0], replace(RIGHT[1], proxy=undo_proxy)])
    session = attach(host, ElevationSession(ElevationShell(accounts={"root": "right"})))

    async def block() -> None:
        async with host.as_user(user="root"):
            session._alive = False

    await asyncio.wait_for(block(), 5)  # a bound: the undo that is called never returns


@pytest.mark.asyncio
async def test_a_named_session_whose_switch_cannot_be_undone_is_ended(undo_proxy: str) -> None:
    session = ElevationSession(ElevationShell(accounts={"root": "right"}))
    creds = [RIGHT[0], replace(RIGHT[1], proxy=undo_proxy)]
    named = host_session(
        "n", session, lambda *_: None, lambda *_: None, lambda _: None, creds=creds, host_id="box"
    )
    await _left(named.as_user(user="root"))
    assert not named.alive


class _OddFrame(BashFrame):
    """A dialect that fails to say what a new shell is told first, once *fails* is set."""

    fails = False

    def script_parsing(self) -> str:
        if self.fails:
            raise OSError("scripted: no statements")
        return super().script_parsing()


@pytest.mark.parametrize("named", [False, True], ids=["host", "named"])
@pytest.mark.asyncio
async def test_a_frame_that_fails_at_the_switch_back_ends_the_session(named: bool) -> None:
    host, frame = _host(creds=RIGHT), _OddFrame()
    host.command_frame = frame
    session = attach(host, ElevationSession(ElevationShell(accounts={"root": "right"})))
    session._frame = frame
    on = (
        host_session(
            "n", session, lambda *_: None, lambda *_: None, lambda _: None, creds=RIGHT, host_id="b"
        )
        if named
        else host
    )

    async def block() -> None:
        async with on.as_user(user="root"):
            frame.fails = True

    with pytest.raises(OSError, match="no statements"):
        await block()
    assert session.shell.user == "root", "the premise"
    assert not session.alive


@pytest.mark.asyncio
async def test_credentials_that_fail_at_the_switch_back_end_the_session(monkeypatch) -> None:
    host = _host(creds=RIGHT)
    session = attach(host, ElevationSession(ElevationShell(accounts={"root": "right"})))

    def fails() -> list[Cred]:
        raise OSError("scripted: no credentials")

    async def block() -> None:
        async with host.as_user(user="root"):
            monkeypatch.setattr(host, "_switch_creds", fails)

    with pytest.raises(OSError, match="no credentials"):
        await block()
    assert session.shell.user == "root", "the premise"
    assert not session.alive
