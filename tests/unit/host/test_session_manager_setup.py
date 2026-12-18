"""SessionManager._apply_session_setup: order, kinds, frame entry, errors, routing."""

import re
from contextlib import suppress
from types import SimpleNamespace

import pytest
from pydantic import SecretStr
from typing_extensions import override

from otto.host import session as session_mod
from otto.host.app_shell import AppShell
from otto.host.command_frame import (
    AshFrame,
    BashFrame,
    CommandFrame,
    ExecInput,
    RawFrame,
    ZephyrFrame,
    shell_prefix,
)
from otto.host.element import Element
from otto.host.errors import RawLandingError, UnsupportedOnUserlandError
from otto.host.login_proxy import Cred
from otto.host.session import ShellSession
from otto.host.session_setup import (
    SESSION_SETUPS,
    SessionSetup,
    SessionSetupError,
    register_session_setup,
)
from otto.host.unix_host import UnixHost
from otto.logger.mode import LogMode
from otto.utils import Status
from tests._fixtures.dialect_shell import DialectSession, DialectShell, DialectStreamSession
from tests._fixtures.fake_shell import is_resync, parse_bash_frame
from tests.conftest import active_context
from tests.unit.host._sessions import session_manager

_PW = SecretStr("pw")
"""The password every fake ``credentials`` pair here carries."""


def _conn(hops=(), login_target="admin", credentials=("admin", _PW)):
    return SimpleNamespace(
        credentials=credentials, login_target=login_target, proxy_hops=list(hops), term="ssh"
    )


class _App(AppShell):
    """The smallest AppShell :class:`DialectShell`'s app state answers."""

    launch = "provision-app"
    prompt = re.compile(r"app> ")
    quit_cmd = "quit"


class _Harness:
    """One manager over DialectSessions; records what the hook saw."""

    def __init__(
        self,
        hook,
        *,
        landing=None,
        target=None,
        hops=(),
        setup_params=None,
        menu=False,
        app=False,
        shell_history=True,
        extra_creds=(),
    ):
        self.shells: list[DialectShell] = []
        self.sessions: list[DialectSession] = []
        self.calls: list[tuple[str, str]] = []  # (kind, user)
        name = f"t5-{id(self)}"

        async def wrapped(session, ctx):
            self.calls.append((ctx.kind, ctx.user))
            await hook(session, ctx)

        register_session_setup(name, wrapped, overwrite=True)
        self.name = name
        launch, quit_line = _App.launch + "\n", _App.quit_cmd + "\n"
        app_kw = {"app_launch": launch, "app_quit": quit_line} if app else {}

        def factory():
            shell = DialectShell(menu=menu, **app_kw)
            s = (DialectStreamSession if app else DialectSession)(
                shell,
                command_frame=landing or target or BashFrame(),
                shell_history=shell_history,
            )
            s._init_timeout = 0.3
            self.shells.append(shell)
            self.sessions.append(s)
            return s

        self.mgr = session_manager(
            # login_target is the LAST hop's login, as
            # ConnectionManager.proxy_hops guarantees (both are derived from
            # one resolve_chain): a fixture that left it at the direct cred
            # would model a chain that cannot exist.
            connections=_conn(hops, login_target=hops[-1].login if hops else "admin"),
            name="h",
            session_factory=factory,
            creds=[Cred(login="admin", password="pw"), *hops, *extra_creds],
            host_id="h",
            command_frame=target,
            landing_frame=landing,
            session_setup=SessionSetup(name=name, params=setup_params or {}),
            shell_history=shell_history,
            retry_backoff=0,
        )

    def unregister(self):
        SESSION_SETUPS.unregister(name=self.name)


async def _export(session, ctx):
    await session.run("export APP_ENV=lab")


async def _enter_python(session, ctx):
    await session.run("which python3")
    await session.send("python3\n")


@pytest.mark.asyncio
async def test_hook_runs_after_the_last_hop_and_sees_the_proxied_user():
    hop = Cred(login="mysql", proxy="su", via="admin")
    h = _Harness(_export, hops=[hop])
    try:
        await h.mgr._ensure_session()
        writes = h.shells[0].writes
        su = next(i for i, w in enumerate(writes) if w == "su - mysql\n")
        hook_cmd = next(i for i, w in enumerate(writes) if "export APP_ENV" in w)
        assert su < hook_cmd
        assert h.calls == [("default", "mysql")]
    finally:
        h.unregister()


@pytest.mark.asyncio
async def test_post_hook_confirmation_runs_unconditionally_on_a_same_frame_host():
    h = _Harness(_export)
    try:
        await h.mgr._ensure_session()
        readies = [w for w in h.shells[0].writes if "READY__" in w]
        assert len(readies) == 2  # landing handshake + post-hook frame entry
        assert readies[0] != readies[1]  # fresh markers
        assert h.sessions[0].opens == 1  # never reopened
    finally:
        h.unregister()


@pytest.mark.asyncio
async def test_two_dialects_bash_landing_zephyr_target():
    h = _Harness(_enter_python, landing=BashFrame(), target=ZephyrFrame())
    try:
        await h.mgr._ensure_session()
        shell = h.shells[0]
        assert shell.commands[0] == ("bash", "which python3")
        assert isinstance(h.sessions[0]._frame, ZephyrFrame)
        r = await h.mgr.run_cmd(cmd="kernel version")
        assert r.output == "zephyr:kernel version"
        assert r.retcode == 0
        assert shell.commands[-1] == ("zephyr", "kernel version")
    finally:
        h.unregister()


@pytest.mark.asyncio
async def test_an_exec_as_a_switched_user_on_a_two_dialect_host_runs_and_is_not_kept():
    """The command frame (Zephyr) has no identity guard: no guard is typed into it, the exec
    runs, and the session, reached by a switch, is closed rather than pooled."""
    root = Cred(login="root", proxy="su", via="admin")
    h = _Harness(_enter_python, landing=BashFrame(), target=ZephyrFrame(), extra_creds=[root])
    try:
        for _ in range(2):
            r = await h.mgr.exec_pooled(
                cmd="kernel version",
                timeout=5.0,
                log=LogMode.NORMAL,
                user="root",
                exec_input=ExecInput(stdin_eof=True),
            )
            assert (r.retcode, r.output) == (0, "zephyr:kernel version")
        assert h.mgr._exec_pools.get(("root", False), []) == []
        assert len(h.sessions) == 2, "each exec opened its own session"
        assert all(s.closed for s in h.sessions)
        assert not any("__otto_as_" in w for shell in h.shells for w in shell.writes)
    finally:
        h.unregister()


class _UnguardedAsh(AshFrame):
    """An ash dialect that declares no identity guard: line limits, and nothing to guard with."""

    identity_guard = CommandFrame.identity_guard


@pytest.mark.asyncio
async def test_a_refused_line_on_an_unguarded_switched_session_still_closes_it():
    """The refusal that types nothing takes the same keep-or-discard decision as an exec's end."""
    root = Cred(login="root", proxy="su", via="admin")
    h = _Harness(_export, target=_UnguardedAsh(), extra_creds=[root])
    try:
        with pytest.raises(UnsupportedOnUserlandError):
            await h.mgr.exec_pooled(
                cmd="x" * 10_000,
                timeout=5.0,
                log=LogMode.NORMAL,
                user="root",
                exec_input=ExecInput(stdin_eof=True),
            )
        assert h.mgr._exec_pools.get(("root", False), []) == []
        assert all(s.closed for s in h.sessions)
    finally:
        h.unregister()


@pytest.mark.asyncio
async def test_hook_may_enter_the_frame_itself_and_run_in_the_target_dialect():
    async def hook(session, ctx):
        await session.send("python3\n")
        await session.enter_frame()
        r = (await session.run("kernel version")).only
        assert r.output == "zephyr:kernel version"

    h = _Harness(hook, landing=BashFrame(), target=ZephyrFrame())
    try:
        await h.mgr._ensure_session()
        readies = [w for w in h.shells[0].writes if "READY__" in w]
        assert len(readies) == 3  # landing + hook's entry + manager's confirmation
    finally:
        h.unregister()


@pytest.mark.asyncio
async def test_hook_that_leaves_the_console_in_the_wrong_shell_fails_at_frame_entry():
    async def hook(session, ctx):
        await session.send("python3\n")  # navigates away; never enters the frame

    h = _Harness(hook)  # same-frame host: target is bash, console now answers zephyr only
    try:
        with pytest.raises(SessionSetupError, match=r"left no shell that answers frame 'bash'"):
            await h.mgr._ensure_session()
        assert h.sessions[0].closed
        assert len(h.sessions) == 1  # no retry
    finally:
        h.unregister()


@pytest.mark.asyncio
async def test_hook_exception_is_wrapped_and_tears_down_without_retry():
    async def hook(session, ctx):
        raise RuntimeError("boom")

    h = _Harness(hook)
    try:
        with pytest.raises(SessionSetupError, match=r"h: session setup .* failed: boom"):
            await h.mgr._ensure_session()
        assert h.sessions[0].closed
        assert len(h.sessions) == 1
    finally:
        h.unregister()


@pytest.mark.asyncio
async def test_raw_landing_writes_nothing_before_the_hook():
    async def hook(session, ctx):
        with pytest.raises(RawLandingError):
            await session.run("ls")
        await session.send("python3\n")

    h = _Harness(hook, landing=RawFrame(), target=ZephyrFrame())
    try:
        await h.mgr._ensure_session()
        assert h.shells[0].writes[0] == "python3\n"
        assert isinstance(h.sessions[0]._frame, ZephyrFrame)
    finally:
        h.unregister()


@pytest.mark.asyncio
async def test_a_raw_landing_run_escapes_as_itself_rather_than_as_a_setup_failure():
    async def hook(session, ctx):
        await session.run("ls")  # framed, in a raw landing: the hook author's bug

    h = _Harness(hook, landing=RawFrame(), target=ZephyrFrame())
    try:
        with pytest.raises(RawLandingError, match="raw landing"):
            await h.mgr._ensure_session()
        assert h.sessions[0].closed
        assert len(h.sessions) == 1  # torn down, not retried — but still named for what it is
    finally:
        h.unregister()


@pytest.mark.asyncio
async def test_a_hook_that_already_lost_the_shell_is_not_relabelled_left_no_shell():
    async def hook(session, ctx):
        # The hook enters the frame itself, the entry fails, and the hook
        # swallows it. The session is dead when the manager's confirmation
        # runs, which is a DIFFERENT diagnosis from "the console answers
        # another dialect" and must not be reported as that one.
        with suppress(ConnectionError):
            await session.enter_frame()

    h = _Harness(hook, landing=RawFrame(), target=ZephyrFrame(), menu=True)
    try:
        with pytest.raises(SessionSetupError, match="already lost the shell"):
            await h.mgr._ensure_session()
        assert h.sessions[0].closed
    finally:
        h.unregister()


@pytest.mark.asyncio
async def test_raw_landing_menu_that_never_moves_fails_at_frame_entry():
    async def hook(session, ctx):
        await session.send("9\n")  # not the transition line

    h = _Harness(hook, landing=RawFrame(), target=ZephyrFrame(), menu=True)
    try:
        with pytest.raises(SessionSetupError, match="left no shell"):
            await h.mgr._ensure_session()
    finally:
        h.unregister()


@pytest.mark.asyncio
async def test_hook_runs_once_per_open_and_named_sessions_get_kind_named():
    h = _Harness(_export)
    try:
        await h.mgr._ensure_session()
        await h.mgr.run_cmd(cmd="echo again")
        await h.mgr.open_session(name="aux")
        assert h.calls == [("default", "admin"), ("named", "admin")]
    finally:
        h.unregister()


@pytest.mark.asyncio
async def test_a_named_session_whose_hook_fails_is_torn_down_and_left_unregistered():
    async def hook(session, ctx):
        raise RuntimeError("boom")

    h = _Harness(hook)
    try:
        with pytest.raises(SessionSetupError, match="failed: boom"):
            await h.mgr.open_session(name="aux")
        assert h.sessions[0].closed
        assert "aux" not in h.mgr._named_sessions  # no half-built entry left behind
    finally:
        h.unregister()


@pytest.mark.asyncio
async def test_exec_is_pooled_on_a_hook_host_and_the_hook_sees_exec_pool():
    h = _Harness(_export)
    try:
        r = await h.mgr.exec_pooled(cmd="id", timeout=10.0, log=LogMode.NORMAL)
        assert r.retcode == 0
        assert ("exec_pool", "admin") in h.calls
    finally:
        h.unregister()


@pytest.mark.asyncio
async def test_an_exec_as_another_user_is_set_up_as_them_and_reuses_their_session():
    """The hook's context names the user the pooled session was opened for.

    Asked twice, the second ``exec`` reuses that session: the hook ran once,
    as root, and the shell the command ran in is root's.
    """
    root = Cred(login="root", proxy="su", via="admin")
    h = _Harness(_export, extra_creds=[root])
    try:
        for _ in range(2):
            r = await h.mgr.exec_pooled(
                cmd="id",
                timeout=10.0,
                log=LogMode.NORMAL,
                user="root",
            )
            assert r.retcode == 0
        assert h.calls == [("exec_pool", "root")]
        assert [s.current_user for s in h.mgr._exec_pools[("root", False)]] == ["root"]
    finally:
        h.unregister()


async def _switch_to_root(session, ctx):
    await session.switch_user(user="root")


@pytest.mark.asyncio
@pytest.mark.parametrize("user", [None, "alice"])
async def test_a_hook_that_leaves_a_pooled_session_as_someone_else_is_refused_by_name(user):
    """A pooled session IS the user it was opened for: a hook's permanent switch is refused.

    The command is never typed, the session is closed and no pool entry
    is left; the error names the host, the hook, both users and the fix.
    """
    root = Cred(login="root", proxy="su", via="admin")
    alice = Cred(login="alice", proxy="su", via="admin")
    h = _Harness(_switch_to_root, extra_creds=[root, alice])
    try:
        with pytest.raises(SessionSetupError) as raised:
            await h.mgr.exec_pooled(cmd="id", timeout=10.0, log=LogMode.NORMAL, user=user)
        opened_for = user or "admin"
        message = str(raised.value)
        assert message.startswith(f"h: session setup {h.name!r} left session ")
        assert f"as 'root', not {opened_for!r}, the user it was opened for" in message
        assert "the handle's as_user" in message
        assert "exec(user=...)" in message
        assert h.mgr._exec_pools.get((opened_for, False), []) == []
        assert h.mgr._named_sessions == {}
        assert all(cmd != "id" for shell in h.shells for _mode, cmd in shell.commands)
    finally:
        h.unregister()


@pytest.mark.asyncio
async def test_a_hook_whose_switch_is_scoped_keeps_the_pooled_session():
    """The control: the same switch inside the handle's as_user leaves the session its user."""

    async def scoped(session, ctx):
        async with session.as_user(user="root"):
            await session.run("true")

    root = Cred(login="root", proxy="su", via="admin")
    h = _Harness(scoped, extra_creds=[root])
    try:
        r = await h.mgr.exec_pooled(cmd="id", timeout=10.0, log=LogMode.NORMAL)
        assert r.retcode == 0
        assert [s.current_user for s in h.mgr._exec_pools[("admin", False)]] == ["admin"]
        assert any(cmd == "id" for shell in h.shells for _mode, cmd in shell.commands)
    finally:
        h.unregister()


@pytest.mark.asyncio
async def test_a_host_without_a_hook_is_unchanged():
    conn = _conn()
    built = []

    def factory():
        s = DialectSession(DialectShell())
        built.append(s)
        return s

    mgr = session_manager(connections=conn, name="h", session_factory=factory, host_id="h")
    await mgr._ensure_session()
    readies = [w for w in built[0].shell.writes if "READY__" in w]
    assert len(readies) == 1


@pytest.mark.asyncio
async def test_a_login_proxy_hop_in_the_landing_shell_takes_the_landing_frame_s_prefix():
    """The hops run before frame entry, so the shell a hop starts gets the LANDING frame's prefix.

    Pinned against the frames themselves rather than a literal. The pair is
    the point: the landing frame has a payload, the command frame renders
    none, so a hop told nothing would mean the command frame was asked.
    """
    hop = Cred(login="mysql", proxy="su", via="admin")
    h = _Harness(
        _enter_python, landing=BashFrame(), target=ZephyrFrame(), hops=[hop], shell_history=False
    )
    try:
        await h.mgr._ensure_session()
        probes = _resyncs_in(h.shells[0])
        assert probes, h.shells[0].writes
        want = shell_prefix(BashFrame(), shell_history=False)
        assert all(want in p for p in probes), probes
        assert "HISTFILE=/dev/null" in want
        assert shell_prefix(ZephyrFrame(), shell_history=False) == ""
    finally:
        h.unregister()


# --- Dry run, AppShell, once-only and the exec pool ------------------------


def _open_counting_transport(events: list[str]) -> type:
    """A ShellSession that records being BUILT and being OPENED, and nothing else."""

    class _Counted(ShellSession):
        def __init__(self, *args, **kw) -> None:
            super().__init__(command_frame=kw.get("command_frame"))
            events.append("built")

        async def open_transport(self) -> None:
            events.append("open")

        async def write_transport(self, data: str) -> None: ...

        async def _take_unread(self) -> str:
            return ""

        async def read_transport_until(self, pattern):
            raise AssertionError("a dry run must not reach a handshake")

        async def close(self) -> None:
            self._alive = False
            self._initialized = False

    return _Counted


@pytest.mark.asyncio
async def test_a_dry_run_on_a_hooked_host_opens_nothing_and_never_calls_the_hook(monkeypatch):
    """A declared hook changes nothing about a dry run: no transport, no hook.

    The decline happens at the HOST, above the manager, so the hook is
    unreachable rather than skipped — which is why the transport double here
    counts construction as well as ``open_transport``: a manager that got as far as
    building a session has already lost this property.
    """
    calls: list[str] = []

    async def fn(session, ctx):
        calls.append(ctx.kind)

    register_session_setup("t5-dry", fn, overwrite=True)
    events: list[str] = []
    monkeypatch.setattr(session_mod, "SshSession", _open_counting_transport(events))
    try:
        with active_context(dry_run=True):
            host = UnixHost(
                ip="10.0.0.1",
                element=Element(name="box"),
                creds=[Cred(login="admin", password="pw")],
                log=LogMode.QUIET,
                session_setup=SessionSetup(name="t5-dry"),
            )
            r = (await host.run("ls -la")).only
        assert r.status == Status.NotRun
        assert events == []
        assert calls == []
    finally:
        SESSION_SETUPS.unregister(name="t5-dry")


@pytest.mark.asyncio
async def test_a_hook_that_raises_inside_an_app_shell_unlocks_and_closes_the_session():
    """The app-shell lock is released, the session closed, the cause preserved."""

    async def hook(session, ctx):
        async with _App(session):
            raise RuntimeError("boom")

    h = _Harness(hook, app=True)
    try:
        with pytest.raises(SessionSetupError, match=r"failed: boom") as caught:
            await h.mgr._ensure_session()
        assert isinstance(caught.value.__cause__, RuntimeError)
        session = h.sessions[0]
        # A stranded lock is the failure that matters: the session would then
        # refuse every later run() with AppShellActiveError instead of the
        # error the hook actually raised.
        assert session._app_shell is None
        assert session.closed
    finally:
        h.unregister()


@pytest.mark.asyncio
async def test_frame_entry_after_an_app_shell_exit_sends_exactly_one_handshake():
    """The exit's quit line, read to the app's end, then ONE target handshake — not two."""

    async def hook(session, ctx):
        async with _App(session):
            pass

    h = _Harness(hook, app=True)
    try:
        await h.mgr._ensure_session()
        writes = h.shells[0].writes
        # the app really was attached
        assert any(
            (framed := parse_bash_frame(w)) is not None and framed.cmd == _App.launch
            for w in writes
        )
        quit_at = writes.index(_App.quit_cmd + "\n")
        readies = [i for i, w in enumerate(writes) if "READY__" in w]
        assert len(readies) == 2, writes  # landing handshake + frame entry
        assert readies[1] > quit_at  # the app's exit ended first
        # The leave read the app's END record: it probed nothing.
        assert not any("RECOVER__" in w for w in writes), writes
        assert h.sessions[0].opens == 1
    finally:
        h.unregister()


@pytest.mark.asyncio
async def test_last_app_is_shared_by_every_handle_of_the_session():
    """The app a setup hook ran is the returned session's ``last_app``."""
    apps: list[_App] = []

    async def hook(session, ctx):
        async with _App(session) as app:
            apps.append(app)

    h = _Harness(hook, app=True)
    try:
        await h.mgr._ensure_session()
        aux = await h.mgr.open_session(name="aux")
        assert len(apps) == 2  # the default session's hook, then the named one's
        assert aux.last_app is apps[-1]
        assert apps[-1].exit_status == 0
    finally:
        h.unregister()


@pytest.mark.asyncio
async def test_frame_entry_carries_the_target_frames_history_prefix():
    """The second handshake's BYTES, sourced from the frame it is entering.

    A raw landing renders no prefix of its own and writes nothing at all, so
    the single write here is frame entry's — and it has to carry BASH's
    suppression payload, which only the target frame can produce.
    """

    async def hook(session, ctx):
        return None

    h = _Harness(hook, landing=RawFrame(), target=BashFrame(), shell_history=False)
    try:
        await h.mgr._ensure_session()
        writes = h.shells[0].writes
        assert len(writes) == 1, writes
        assert "READY__" in writes[0]
        # Behind the line's anchor (whole_line_echo), which has to open it.
        assert writes[0].index(BashFrame().quiet_history()) < writes[0].index("stty -echo")
        assert RawFrame().quiet_history() == ""  # the landing could not have supplied it
    finally:
        h.unregister()


class _LandingParsing(BashFrame):
    """A bash-shaped landing frame whose script-line statements are its own."""

    @override
    def script_parsing(self) -> str:
        return ": landing-statements; "


class _TargetParsing(BashFrame):
    """A bash-shaped command frame whose script-line statements are its own."""

    @override
    def script_parsing(self) -> str:
        return ": target-statements; "


def _resyncs_in(shell: DialectShell) -> list[str]:
    """The resync probes typed into *shell*: the lines each new shell is told first."""
    return [w for w in shell.writes if is_resync(w)]


@pytest.mark.parametrize("where", ["hook", "named"])
@pytest.mark.asyncio
@pytest.mark.usefixtures("virtual_clock")
async def test_a_switch_after_a_raw_landing_tells_the_new_shell_the_bash_prefix(where):
    """The prefix is the frame the session is IN when it switches, not its landing frame (#1346).

    A raw landing renders no prefix; once the hook has entered bash, the
    shell a switch starts must still be told bash's statements, on the
    hook's own handle and on a named session handed out afterwards.
    """
    root = Cred(login="root", proxy="su", via="admin")

    async def hook(session, ctx):
        await session.enter_frame()
        if where == "hook" and ctx.kind == "default":
            async with session.as_user(user="root"):
                pass

    h = _Harness(hook, landing=RawFrame(), target=BashFrame(), extra_creds=[root])
    try:
        await h.mgr._ensure_session()
        shell = h.shells[0]
        if where == "named":
            aux = await h.mgr.open_session(name="aux")
            shell = h.shells[1]
            async with aux.as_user(user="root"):
                pass
            await aux.switch_user(user="root")
        probes = _resyncs_in(shell)
        assert probes, shell.writes
        assert all(BashFrame().script_parsing() in p for p in probes), probes
    finally:
        h.unregister()


@pytest.mark.asyncio
async def test_a_named_session_s_switch_types_the_target_frame_s_statements():
    """Distinct landing and target statements: the switch after frame entry types the target's."""
    root = Cred(login="root", proxy="su", via="admin")
    h = _Harness(_export, landing=_LandingParsing(), target=_TargetParsing(), extra_creds=[root])
    try:
        await h.mgr._ensure_session()
        aux = await h.mgr.open_session(name="aux")
        await aux.switch_user(user="root")
        probes = _resyncs_in(h.shells[1])
        assert probes, h.shells[1].writes
        assert all(": target-statements; " in p for p in probes), probes
        assert not any(": landing-statements; " in p for p in probes), probes
    finally:
        h.unregister()


@pytest.mark.asyncio
async def test_as_user_inside_a_hooked_session_does_not_re_run_the_hook():
    """An identity change inside an established session is not a new session.

    Both live sessions are used inside the block — the elevated one through
    its own handle, the default one through the manager — because "the hook
    ran once" is only a claim about a session that is ASKED FOR again. A
    manager that re-established either would re-run the hook here.
    """
    root = Cred(login="root", proxy="su", via="admin")
    h = _Harness(_export, extra_creds=[root])
    try:
        await h.mgr._ensure_session()
        aux = await h.mgr.open_session(name="aux")
        assert h.calls == [("default", "admin"), ("named", "admin")]
        async with aux.as_user(user="root"):
            assert aux.current_user == "root"
            assert (await aux.run("id -un")).only.retcode == 0
            assert (await h.mgr.run_cmd(cmd="echo hi")).retcode == 0
        assert aux.current_user == "admin"
        assert h.calls == [("default", "admin"), ("named", "admin")]  # never again
        assert [s.opens for s in h.sessions] == [1, 1]
    finally:
        h.unregister()


@pytest.mark.asyncio
async def test_a_hook_that_raises_on_the_exec_pool_surfaces_from_exec():
    """exec() on a hooked host is a pooled session, so a hook failure is exec's."""

    async def hook(session, ctx):
        raise RuntimeError("boom")

    h = _Harness(hook)
    try:
        with pytest.raises(SessionSetupError, match=r"session setup .* failed: boom"):
            await h.mgr.exec_pooled(cmd="id", timeout=10.0, log=LogMode.NORMAL)
        assert [kind for kind, _user in h.calls] == ["exec_pool"]
    finally:
        h.unregister()


# --- The four BUILD sites -------------------------------------------------
#
# Every test above supplies a `session_factory`, which short-circuits both
# `_build_session` and `open_session`'s transport arms — so the four places
# that actually hand a frame to a constructed session never run. These stand
# the two transports (and telnet's client) up as recorders instead, which is
# the only way "sessions are BUILT with the landing frame" is pinned at all.


def _recording_transport(built: list) -> type:
    """A ShellSession that records the ``command_frame`` it was HANDED.

    The raw keyword, not ``self._frame``: ``ShellSession.__init__`` resolves
    ``None`` to a fresh ``BashFrame()``, which would make "handed nothing" and
    "handed bash" indistinguishable.
    """

    class _Recorded(ShellSession):
        def __init__(self, *args, **kw) -> None:
            super().__init__(command_frame=kw.get("command_frame"))
            self.handed_frame = kw.get("command_frame")
            built.append(self)

        async def open_transport(self) -> None: ...

        async def write_transport(self, data: str) -> None: ...

        async def _take_unread(self) -> str:
            return ""

        async def read_transport_until(self, pattern):
            raise AssertionError("the build-site test must not reach a handshake")

        async def close(self) -> None:
            self._alive = False
            self._initialized = False

        async def _ensure_initialized(self) -> None:
            self._initialized = True
            self._alive = True

    return _Recorded


class _StubTelnetClient:
    """What ``open_session``'s telnet arm dials, minus the socket."""

    def __init__(self, *args, **kw) -> None:
        self.reader = None
        self.writer = None
        self.options = SimpleNamespace(write_chunk_size=None, write_chunk_delay=None)

    async def connect(self) -> None: ...

    async def close(self) -> None: ...


def _term_conn(term):
    """Exactly what `_build_session` and `open_session` read off a ConnectionManager."""
    opts = SimpleNamespace(write_chunk_size=None, write_chunk_delay=None)

    async def ssh():
        return object()

    async def telnet():
        return SimpleNamespace(reader=None, writer=None, options=opts)

    async def telnet_target():
        return SimpleNamespace(host="10.0.0.1", port=23)

    return SimpleNamespace(
        term=term,
        credentials=("admin", _PW),
        login_target="admin",
        proxy_hops=[],
        telnet_options=opts,
        ssh=ssh,
        telnet=telnet,
        telnet_target=telnet_target,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("term", ["ssh", "telnet"])
@pytest.mark.parametrize("path", ["default", "named"])
@pytest.mark.parametrize("has_landing", [True, False], ids=["landing", "no-landing"])
async def test_every_transport_arm_builds_the_session_with_the_landing_frame(
    monkeypatch, term, path, has_landing
):
    built: list = []
    recorded = _recording_transport(built)
    monkeypatch.setattr(session_mod, "SshSession", recorded)
    monkeypatch.setattr(session_mod, "TelnetSession", recorded)
    monkeypatch.setattr(session_mod, "TelnetClient", _StubTelnetClient)

    landing = BashFrame() if has_landing else None
    command = ZephyrFrame()
    mgr = session_manager(
        connections=_term_conn(term),
        name="h",
        host_id="h",
        command_frame=command,
        landing_frame=landing,
    )

    if path == "default":
        await mgr._ensure_session()
    else:
        await mgr.open_session(name="aux")

    assert len(built) == 1
    # The landing frame when one is declared, the command frame otherwise --
    # identity, not equality, so a site reverted to `self._command_frame`
    # cannot pass by rendering the same bytes.
    assert built[0].handed_frame is (landing if has_landing else command)


def test_a_session_without_a_terminal_does_not_win_on_a_hooked_host():
    """The `hooked` clause: a session without a terminal cannot run setup."""
    register_session_setup("t5-exec-route", _export, overwrite=True)

    try:
        hooked = session_manager(
            connections=_conn(),
            name="h",
            host_id="h",
            session_setup=SessionSetup(name="t5-exec-route"),
        )
        assert "cannot run the session setup 't5-exec-route'" in (
            hooked.no_terminal_limitation() or ""
        )
        # The same manager without the hook can open one, so this cannot be
        # satisfied by refusing it everywhere.
        plain = session_manager(connections=_conn(), name="h", host_id="h")
        assert plain.no_terminal_limitation() is None
    finally:
        SESSION_SETUPS.unregister(name="t5-exec-route")
