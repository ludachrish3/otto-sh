"""Unit tests for host privilege elevation (sudo / su / as_user)."""

import ast
import asyncio
import inspect
import re
from typing import get_args
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pydantic import SecretStr

from otto.host import host as host_module
from otto.host.element import Element
from otto.host.errors import UnsupportedOnUserlandError
from otto.host.host import CredentialExpect, ElevatedCommand
from otto.host.login_proxy import Cred, register_login_proxy
from otto.host.option_specs import UserlandOptionsSpec
from otto.host.options import UserlandOptions
from otto.host.secret_wire import reveal
from otto.host.userland import Userland
from otto.logger.mode import LogMode
from otto.result import CommandResult
from otto.utils import Status
from tests._fixtures.fake_shell import ShellModel, is_resync
from tests.unit.host._sessions import host_session

_SUDO_LINE = re.compile(r"SUDO_PROMPT='(otto-sudo-[A-Za-z0-9]{16}:)' sudo -S (.*)", re.DOTALL)
"""The sudo line ``_elevate`` builds: group 1 the per-command prompt, group 2 sudo's argv."""


def _sudo_parts(cmd: str) -> tuple[str, str]:
    """Split a sudo line into (prompt, argv tail), failing if it is not one."""
    m = _SUDO_LINE.fullmatch(cmd)
    assert m is not None, f"not otto's sudo line: {cmd!r}"
    return m.group(1), m.group(2)


def _sudo_answer(cmd: str, password: str, user: str, host: str = "box") -> CredentialExpect:
    """The one answer a sudo line *cmd* must carry: its own prompt, escaped, once."""
    prompt, _tail = _sudo_parts(cmd)
    return CredentialExpect(
        re.escape(prompt), SecretStr(password), user=user, host=host, refused_on_repeat=True
    )


_V_LINE = re.compile(
    r"<&3 SUDO_PROMPT='(otto-sudo-[A-Za-z0-9]{16}:)' sudo -S -v \|\| exit; exec 3<&-; sudo -n (.*)",
    re.DOTALL,
)
"""An ``exec``'s sudo line: validate on fd 3, then run non-interactively; group 2 sudo's argv."""


def _v_parts(cmd: str) -> tuple[str, str]:
    """Split an exec's sudo line into (prompt, argv tail), failing if it is not one."""
    m = _V_LINE.fullmatch(cmd)
    assert m is not None, f"not otto's exec sudo line: {cmd!r}"
    return m.group(1), m.group(2)


def _v_answer(cmd: str, password: str, user: str, host: str = "box") -> CredentialExpect:
    """The one answer an exec's sudo line *cmd*, either form, must carry: its own prompt, once."""
    prompt = _exec_prompt(cmd)
    return CredentialExpect(
        re.escape(prompt), SecretStr(password), user=user, host=host, refused_on_repeat=True
    )


_S_LINE = re.compile(
    r"<&3 3<&- SUDO_PROMPT='(otto-sudo-[A-Za-z0-9]{16}:)' sudo -S \"\$\{SHELL:-/bin/sh\}\" -c (.*)",
    re.DOTALL,
)
"""An exec's shell-form sudo line, password on fd 3; group 2 the session shell's script."""


def _s_parts(cmd: str) -> tuple[str, str]:
    """Split an exec's shell-form sudo line into (prompt, the script ``sh -c`` runs)."""
    import shlex

    m = _S_LINE.fullmatch(cmd)
    assert m is not None, f"not otto's exec shell-form sudo line: {cmd!r}"
    (script,) = shlex.split(m.group(2))
    return m.group(1), script


def _exec_prompt(cmd: str) -> str:
    """The prompt of an exec's sudo line in either form."""
    return (_s_parts if cmd.startswith("<&3 3<&-") else _v_parts)(cmd)[0]


def _su_answer(password: str, host: str = "box") -> CredentialExpect:
    return CredentialExpect(
        "[Pp]assword:", SecretStr(password), user="root", host=host, settles=True
    )


def _without_resync(sent: list[str]) -> list[str]:
    """Drop the login-proxy engine's post-transition echo-proof `$?`-digit
    resync probes.

    ``run_proxy``/``run_undo`` now end every hop with a resync (see
    ``otto.host.login_proxy._resync_shell``) — filter its noise out before
    asserting on the exact send sequence a test cares about.

    Read through :func:`~tests._fixtures.fake_shell.is_resync`.
    """
    wire = [reveal(s) for s in sent]  # a password send arrives as SecretStr
    return [s for s in wire if not is_resync(s)]


def _model_io(*, prompts: bool = True, user: str = "admin", **model_kw):
    """A ShellModel plus the two closures a ProxyIO-ish fake needs.

    The model tracks the `su` lines it is sent, so the identity it reports in
    a probe reply follows the switch under test instead of being pinned per
    test -- which is what makes the resync's identity check meaningful here
    rather than something every fake has to be told the answer to.
    """
    shell = ShellModel(user=user, challenges=prompts, **model_kw)

    def wrote(text: str) -> None:
        shell.wrote(text)

    def reply() -> str:
        out = shell.reply()
        return out if out is not None else ""

    return shell, wrote, reply


def _mock_session_mgr(*, prompts: bool = True, user: str = "admin", **model_kw):
    """AsyncMock session-mgr backed by an honest :class:`ShellModel`.

    ``expect`` returns a STRING (AsyncMock's default MagicMock violates the
    ``ProxyIO`` return contract, which used to be invisible because nothing
    read it), and probe replies carry the model's current user so the resync
    can check identity.
    """
    mgr = AsyncMock()
    shell, wrote, reply = _model_io(prompts=prompts, user=user, **model_kw)

    async def _send(text, **_kw) -> None:
        wrote(text)

    async def _expect(_pat, timeout=10.0, log=None) -> str:
        return reply()

    mgr.send = AsyncMock(side_effect=_send)
    mgr.expect = AsyncMock(side_effect=_expect)
    mgr.shell = shell
    mgr._set_current_user = MagicMock()
    # The live default session the switch is typed into: the same one at the undo.
    mgr._live_default_session = MagicMock(return_value=MagicMock(name="default-session"))
    # One `user` for both sides on purpose. Setting `current_user` apart from
    # the model's starting identity describes a session that believes it is
    # someone the shell is not, and the undo's identity check reads the
    # resulting mismatch as a failed transition -- a fake disagreeing with
    # itself, presenting as a product bug.
    mgr.current_user = user
    return mgr


@pytest.mark.asyncio
async def test_perform_switch_builds_command_and_returns_target():
    from otto.host.login_proxy import perform_switch

    sent = []

    _shell, wrote, reply = _model_io(prompts=True)

    class _Io:
        async def send(self, text, log=LogMode.NORMAL):
            text = reveal(text)  # what the transport writes
            sent.append((text, log))
            wrote(text)

        async def expect(self, pat, timeout=10.0, **_kw):
            return reply()

    applied = await perform_switch(
        _Io(), [Cred(login="root", password="rootpw")], "root", None, "", "h"
    )
    assert applied[-1].login == "root"
    assert ("su - root\n", LogMode.NORMAL) in sent
    assert ("rootpw\n", LogMode.NEVER) in sent


@pytest.mark.asyncio
async def test_perform_switch_no_user_means_root_no_quote():
    from otto.host.login_proxy import perform_switch

    sent = []

    # No password anywhere in this test, so the shell it describes is one
    # that does not challenge.
    _shell, wrote, reply = _model_io(prompts=False)

    class _Io:
        async def send(self, text, log=LogMode.NORMAL):
            text = reveal(text)  # what the transport writes
            sent.append(text)
            wrote(text)

        async def expect(self, pat, timeout=10.0, **_kw):
            return reply()

    applied = await perform_switch(_Io(), [], "", None, "", "h")
    assert (applied[-1].login or "root") == "root"
    assert "su -\n" in sent  # bare `su`, no username, no password sent


@pytest.mark.asyncio
async def test_switch_user_records_current_user():
    from otto.host.unix_host import UnixHost

    host = UnixHost(
        ip="10.0.0.1",
        element=Element(name="box"),
        creds=[Cred(login="admin", password="secret"), Cred(login="root", password="rootpw")],
        log=LogMode.QUIET,
    )
    host._session_mgr = _mock_session_mgr()
    await host.switch_user(user="root")
    host._session_mgr._set_current_user.assert_called_once_with("root")


@pytest.mark.asyncio
@pytest.mark.usefixtures("virtual_clock")
async def test_as_user_restores_previous_user():
    from otto.host.unix_host import UnixHost

    host = UnixHost(
        ip="10.0.0.1",
        element=Element(name="box"),
        creds=[Cred(login="admin", password="secret"), Cred(login="root", password="rootpw")],
        log=LogMode.QUIET,
    )
    mgr = _mock_session_mgr(user="admin")
    host._session_mgr = mgr
    async with host.as_user(user="root"):
        pass
    calls = [c.args[0] for c in mgr._set_current_user.call_args_list]
    assert calls == ["root", "admin"]  # entered as root, restored to admin


@pytest.mark.asyncio
async def test_embedded_run_sudo_raises():
    from otto.host.embedded_host import ZephyrHost

    host = ZephyrHost(ip="192.0.2.1", element=Element(name="zephyr37_fat"), log=LogMode.QUIET)
    with pytest.raises(NotImplementedError, match="sudo"):
        await host.run("ls", sudo=True)


@pytest.mark.asyncio
async def test_run_without_sudo_is_unchanged():
    from otto.host.local_host import LocalHost

    host = LocalHost()
    captured = {}

    async def fake_run_one(
        cmd,
        expects=None,
        timeout=None,
        log=LogMode.NORMAL,
        user=None,
        exec_escapes=False,
        owned=False,
    ):
        captured["cmd"] = cmd
        return CommandResult(status=Status.Success, output="", command=cmd, retcode=0)

    with patch.object(host, "_run_one", new=fake_run_one):
        await host.run("id")
    assert captured["cmd"] == "id"  # no wrapping


def _capture_run_one(host):
    captured = {}

    async def fake_run_one(
        cmd,
        expects=None,
        timeout=None,
        log=LogMode.NORMAL,
        user=None,
        exec_escapes=False,
        owned=False,
    ):
        captured["cmd"] = cmd
        captured["expects"] = expects
        return CommandResult(status=Status.Success, output="", command=cmd, retcode=0)

    return captured, fake_run_one


async def _every_probe_succeeds(cmd: str, **_kwargs: object) -> CommandResult:
    """An ``exec`` stand-in on which every capability probe answers yes.

    A bare :class:`~otto.host.unix_host.UnixHost` declares nothing, so its
    first ``run(sudo=True)`` genuinely probes — over ``exec``, which is a
    different channel from the persistent session ``run`` uses, so patching
    ``_run_one`` alone leaves the probes reaching for a real connection.

    Answering yes to everything rather than to a named command: which
    spelling the elevation probe issues belongs to
    ``tests/unit/host/test_userland.py``, and a test that repeated it here
    would break on a rewording that changed nothing. Yes-to-everything lands
    on ``sudo`` because that is the first mechanism tried, which is the same
    property those tests pin directly.
    """
    return CommandResult(status=Status.Success, output="", command=cmd, retcode=0)


@pytest.mark.asyncio
async def test_unix_run_sudo_wraps_and_injects_password_expect():
    from otto.host.unix_host import UnixHost

    host = UnixHost(
        ip="10.0.0.1",
        element=Element(name="box"),
        creds=[Cred(login="admin", password="secret")],
        log=LogMode.QUIET,
    )
    captured, fake = _capture_run_one(host)
    with (
        patch.object(host, "_run_one", new=fake),
        patch.object(host, "exec", new=_every_probe_succeeds),
    ):
        await host.run("apt update", sudo=True)
    assert _sudo_parts(captured["cmd"])[1] == "apt update"
    assert captured["expects"] == [_sudo_answer(captured["cmd"], "secret", "admin")]


@pytest.mark.asyncio
async def test_parse_reaches_an_elevated_run():
    from otto.host.local_host import LocalHost
    from tests.unit.host.test_parsing import Row

    host = LocalHost()

    async def fake_run_one(cmd, **_kwargs):
        return CommandResult(status=Status.Success, output="1 ann", command=cmd, retcode=0)

    with patch.object(host, "_run_one", new=fake_run_one):
        result = (await host.run("id", sudo=True, parse=Row)).only
    assert result.parsed == Row(id=1, name="ann")


@pytest.mark.asyncio
async def test_localhost_sudo_wraps_without_password_expect():
    from otto.host.local_host import LocalHost

    host = LocalHost()
    captured, fake = _capture_run_one(host)
    with patch.object(host, "_run_one", new=fake):
        await host.run("id", sudo=True)
    assert _sudo_parts(captured["cmd"])[1] == "id"
    assert captured["expects"] == []  # passwordless: no injected expect


@pytest.mark.asyncio
async def test_sudo_preserves_caller_expects():
    from otto.host.unix_host import UnixHost

    host = UnixHost(
        ip="10.0.0.1",
        element=Element(name="box"),
        creds=[Cred(login="admin", password="secret")],
        log=LogMode.QUIET,
    )
    captured, fake = _capture_run_one(host)
    with (
        patch.object(host, "_run_one", new=fake),
        patch.object(host, "exec", new=_every_probe_succeeds),
    ):
        await host.run("rm -i x", expects=("remove.*\\?", "y\n"), sudo=True)
    # password expect first, caller's expect preserved after
    assert captured["expects"][0] == _sudo_answer(captured["cmd"], "secret", "admin")
    assert ("remove.*\\?", "y\n") in captured["expects"]


@pytest.mark.asyncio
async def test_switch_user_sends_su_and_password():
    from otto.host.unix_host import UnixHost

    host = UnixHost(
        ip="10.0.0.1",
        element=Element(name="box"),
        creds=[Cred(login="admin", password="secret"), Cred(login="root", password="rootpw")],
        log=LogMode.NORMAL,  # NORMAL host so the su exchange's per-command modes pass through
    )
    host._session_mgr = _mock_session_mgr()
    await host.switch_user(user="root")
    host._session_mgr.send.assert_any_await("su - root\n", log=LogMode.NORMAL)
    host._session_mgr.send.assert_any_await(SecretStr("rootpw"), log=LogMode.NEVER)


@pytest.mark.asyncio
async def test_switch_user_default_is_root_no_user_arg():
    from otto.host.unix_host import UnixHost

    host = UnixHost(
        ip="10.0.0.1",
        element=Element(name="box"),
        creds=[Cred(login="admin", password="secret")],
        log=LogMode.NORMAL,
    )
    host._session_mgr = _mock_session_mgr(prompts=False)
    host._session_mgr.expect.return_value = "Password:"
    await host.switch_user()  # default root, no creds entry for root → no password sent
    host._session_mgr.send.assert_any_await("su -\n", log=LogMode.NORMAL)


@pytest.mark.asyncio
async def test_embedded_switch_user_raises():
    from otto.host.embedded_host import ZephyrHost

    host = ZephyrHost(ip="192.0.2.1", element=Element(name="zephyr37_fat"), log=LogMode.QUIET)
    with pytest.raises(NotImplementedError, match="su"):
        await host.switch_user(user="root")


@pytest.mark.asyncio
@pytest.mark.usefixtures("virtual_clock")
async def test_as_user_switches_then_exits():
    from otto.host.unix_host import UnixHost

    host = UnixHost(
        ip="10.0.0.1",
        element=Element(name="box"),
        creds=[Cred(login="admin", password="secret"), Cred(login="root", password="rootpw")],
        log=LogMode.QUIET,
    )
    host._session_mgr = _mock_session_mgr()
    async with host.as_user(user="root"):
        pass
    sent = [c.args[0] for c in host._session_mgr.send.await_args_list]
    assert "su - root\n" in sent  # entered
    assert "exit\n" in sent  # returned
    assert sent.index("su - root\n") < sent.index("exit\n")


@pytest.mark.asyncio
async def test_embedded_as_user_raises():
    from otto.host.embedded_host import ZephyrHost

    host = ZephyrHost(ip="192.0.2.1", element=Element(name="zephyr37_fat"), log=LogMode.QUIET)
    with pytest.raises(NotImplementedError, match=r"as_user|su"):
        async with host.as_user(user="root"):
            pass


@pytest.mark.asyncio
async def test_switch_user_password_not_logged(caplog):
    """Regression: su password must NOT appear in logs (transport-level seam).

    Mocks at the ShellSession (transport) level so SessionManager._log_command
    executes normally — proves the QUIET guard in the actual code path, not
    a mock that skips the logging seam entirely.
    """
    import logging

    from otto.host.session import ShellSession
    from otto.host.unix_host import UnixHost

    host = UnixHost(
        ip="10.0.0.1",
        element=Element(name="box"),
        creds=[Cred(login="admin", password="secret"), Cred(login="root", password="rootpw")],
        log=LogMode.NORMAL,
    )

    # Mock at the transport layer: give the SessionManager a live-looking
    # ShellSession so _ensure_session's fast-path fires and no real connect
    # is attempted. send/expect on the transport are AsyncMocks.
    mock_transport = MagicMock(spec=ShellSession)
    mock_transport.alive = True
    mock_transport.current_user = "admin"
    _model, _wrote, _reply = _model_io(prompts=True)

    async def _mock_transport_send(text, **_kw):
        _wrote(text)

    mock_transport.send = AsyncMock(side_effect=_mock_transport_send)
    mock_transport.expect = AsyncMock(side_effect=lambda *_a, **_k: _reply())
    host._session_mgr._session = mock_transport

    with caplog.at_level(logging.INFO, logger="otto"):
        await host.switch_user(user="root")

    # The su command line must be logged (proves suppression is surgical).
    assert "su - root" in caplog.text
    # The password must NOT appear in the logs.
    assert "rootpw" not in caplog.text


@pytest.mark.asyncio
async def test_switch_user_quotes_special_char_username():
    """switch_user shlex-quotes usernames that contain shell-special characters."""
    from otto.host.unix_host import UnixHost

    host = UnixHost(
        ip="10.0.0.1",
        element=Element(name="box"),
        creds=[Cred(login="admin", password="secret")],
        log=LogMode.QUIET,
    )
    # Replace the session manager with a mock to capture what was sent.
    host._session_mgr = _mock_session_mgr(prompts=False)

    await host.switch_user(user="od d")  # space in username — must be shell-quoted

    # The first send must be the shlex-quoted su command.
    first_call = host._session_mgr.send.await_args_list[0]
    assert first_call.args[0] == "su - 'od d'\n"


@pytest.mark.asyncio
async def test_embedded_current_user_is_empty_loginless():
    from otto.host.embedded_host import ZephyrHost

    host = ZephyrHost(ip="192.0.2.1", element=Element(name="zephyr37_fat"), log=LogMode.QUIET)
    assert host.current_user == ""  # loginless embedded shell


# ---------------------------------------------------------------------------
# Task 6: switch_user/as_user routed through the login-proxy engine
# ---------------------------------------------------------------------------

_MULTI_HOP_CREDS = [
    Cred(login="root", password="rootpw"),
    Cred(login="admin", password="adminpw", via="root"),
    Cred(login="mysql", password="mysqlpw", via="admin"),
]


@pytest.mark.asyncio
@pytest.mark.usefixtures("virtual_clock")
async def test_as_user_multi_hop_undoes_in_reverse():
    """as_user to a cred reached via a chain (root -> admin -> mysql) applies

    both hops on entry and undoes both (2 exits) on exit, in reverse order.
    """
    from otto.host.unix_host import UnixHost

    host = UnixHost(
        ip="10.0.0.1",
        element=Element(name="box"),
        creds=_MULTI_HOP_CREDS,
        log=LogMode.QUIET,
    )
    mgr = _mock_session_mgr(user="root")
    host._session_mgr = mgr

    async with host.as_user(user="mysql"):
        sent_inside = [c.args[0] for c in mgr.send.await_args_list]
        assert "su - admin\n" in sent_inside
        assert "su - mysql\n" in sent_inside
        assert sent_inside.index("su - admin\n") < sent_inside.index("su - mysql\n")

    sent = [c.args[0] for c in mgr.send.await_args_list]
    assert sent.count("exit\n") == 2  # one exit per hop, undone in reverse

    set_user_calls = [c.args[0] for c in mgr._set_current_user.call_args_list]
    assert set_user_calls == ["mysql", "root"]  # entered as mysql, restored to root


@pytest.mark.asyncio
async def test_switch_user_from_via_user_runs_only_final_hop():
    """switch_user to a proxied cred, already logged in as its `via` user,

    applies only the final hop — no redundant re-switch to the via account.
    """
    from otto.host.unix_host import UnixHost

    host = UnixHost(
        ip="10.0.0.1",
        element=Element(name="box"),
        creds=_MULTI_HOP_CREDS,
        log=LogMode.QUIET,
    )
    mgr = _mock_session_mgr(user="admin")  # already at mysql's `via` user
    host._session_mgr = mgr

    await host.switch_user(user="mysql")

    sent = [c.args[0] for c in mgr.send.await_args_list]
    assert _without_resync(sent) == ["su - mysql\n", "mysqlpw\n"]  # no "su admin" hop re-run
    mgr._set_current_user.assert_called_once_with("mysql")


@pytest.mark.asyncio
async def test_host_session_switch_user_on_proxied_cred_stamps_current_user():
    """HostSession.switch_user on a proxied cred (reached via another login)

    resolves the chain and stamps current_user with the final hop's login.
    """
    from unittest.mock import AsyncMock, MagicMock

    from otto.host.session import ShellSession

    shell = MagicMock(spec=ShellSession)
    shell.current_user = "admin"  # already at mysql's `via` user
    _model, _wrote, _reply = _model_io(prompts=True)

    async def _shell_send(text, **_kw):
        _wrote(text)

    shell.send = AsyncMock(side_effect=_shell_send)
    shell.expect = AsyncMock(side_effect=lambda *_a, **_k: _reply())
    hs = host_session(
        "n",
        shell,
        lambda *_: None,
        lambda *_: None,
        lambda _: None,
        creds=_MULTI_HOP_CREDS,
        host_id="n",
    )

    await hs.switch_user(user="mysql")

    assert hs.current_user == "mysql"
    sent = [c.args[0] for c in shell.send.await_args_list]
    assert _without_resync(sent) == ["su - mysql\n", "mysqlpw\n"]  # only the final hop ran


@pytest.mark.asyncio
async def test_sudo_password_reflects_current_user_after_switch():
    """Regression (Task 4 review fold-in): _sudo_password must key off the

    CURRENT user's password after switch_user, not the login user's — proven
    through the real SessionManager/switch_user path (not a stub that skips
    the current_user bookkeeping).
    """
    from unittest.mock import AsyncMock, MagicMock

    from otto.host.session import ShellSession
    from otto.host.unix_host import UnixHost

    host = UnixHost(
        ip="10.0.0.1",
        element=Element(name="box"),
        creds=[Cred(login="admin", password="adminpw"), Cred(login="root", password="rootpw")],
        log=LogMode.NORMAL,
    )

    mock_transport = MagicMock(spec=ShellSession)
    mock_transport.alive = True
    mock_transport.current_user = "admin"
    _model, _wrote, _reply = _model_io(prompts=True)

    async def _mock_transport_send(text, **_kw):
        _wrote(text)

    mock_transport.send = AsyncMock(side_effect=_mock_transport_send)
    mock_transport.expect = AsyncMock(side_effect=lambda *_a, **_k: _reply())
    host._session_mgr._session = mock_transport

    # Before any switch: sudo uses the login user's (admin's) password.
    assert host._sudo_password() == SecretStr("adminpw")

    await host.switch_user(user="root")

    # After switching: current_user is root, and sudo must use ROOT's
    # password — not admin's (the login user's) — for the *current* user.
    assert host.current_user == "root"
    assert host._sudo_password() == SecretStr("rootpw")


# Chain used by the undo-observability tests: root (direct) -> admin -> mysql,
# where BOTH hops use a fake proxy WITH a custom undo, so run_undo drives the
# custom-undo branch (which reads ctx.via) instead of the default `exit` branch
# (which never reads via). This is what makes the reverse-undo `via` ordering
# — the trickiest line in the task — actually observable.
def _fake_undo_chain(proxy_name: str) -> list[Cred]:
    return [
        Cred(login="root", password="rootpw"),
        Cred(login="admin", password="adminpw", proxy=proxy_name, via="root"),
        Cred(login="mysql", password="mysqlpw", proxy=proxy_name, via="admin"),
    ]


@pytest.mark.asyncio
@pytest.mark.usefixtures("virtual_clock")
async def test_as_user_undo_via_ordering_observable_host():
    """Host path (PosixPrivilege.as_user): a proxy with a CUSTOM undo lets us

    observe the ``via`` the undo loop passes for each hop. Undo runs in reverse
    (innermost first), so undo #1 (mysql) must see via=admin and undo #2 (admin)
    must see via=root — with the FULL via cred (password intact), not a bare
    ``Cred(login=...)``. Guards the ``applied[-i-2]`` reverse index + the
    full-cred-lookup fix; with the wrong index or a bare cred this fails.
    """
    from otto.host.unix_host import UnixHost

    captured: list[tuple[str, str, str | None]] = []

    async def fake_fn(io, ctx):
        await io.send(f"become {ctx.target.login}\n")

    async def fake_undo(io, ctx):
        captured.append(
            (
                ctx.target.login,
                ctx.via.login,
                None if ctx.via.password is None else ctx.via.password.get_secret_value(),
            )
        )
        await io.send("leave\n")

    register_login_proxy("task6-fake-undo-host", fake_fn, undo=fake_undo, overwrite=True)

    host = UnixHost(
        ip="10.0.0.1",
        element=Element(name="box"),
        creds=_fake_undo_chain("task6-fake-undo-host"),
        log=LogMode.QUIET,
    )
    # This proxy drives a `become`/`leave` wrapper rather than `su`, so the
    # model is told that verb: otherwise the shell it stands for would report
    # the same identity forever and the resync's identity check -- which every
    # hop now runs -- would read a working switch as one that never took.
    mgr = _mock_session_mgr(
        user="root",
        switch_re=re.compile(r"^\s*become\b(.*)$", re.MULTILINE),
        exit_re=re.compile(r"^\s*leave\s*$", re.MULTILINE),
    )
    host._session_mgr = mgr

    async with host.as_user(user="mysql"):
        assert captured == []  # nothing undone until the block exits

    # (target, via.login, via.password), in the order run_undo fired them.
    assert captured == [
        ("mysql", "admin", "adminpw"),  # undo #1: reverse-innermost, via = admin cred
        ("admin", "root", "rootpw"),  # undo #2: via = root cred (the prior user)
    ]


@pytest.mark.asyncio
@pytest.mark.usefixtures("virtual_clock")
async def test_as_user_resolves_the_via_cred_under_the_terms_scope_both_ways():
    """Forward and undo must resolve one login's cred the SAME way (cred-scope 3.3).

    `root` exists twice here -- unscoped, and scoped to telnet with its own
    password -- which is the shape a device with a separate console account
    table has. The undo loop already looked the via account up under the
    host's term; the forward path did not, so a switch typed the unix
    password going in and the telnet one coming out. Both directions are
    asserted here, because either one alone passes with the bug half-fixed.
    """
    from otto.host.unix_host import UnixHost

    forward: list[tuple[str, str, str | None]] = []
    undone: list[tuple[str, str, str | None]] = []

    async def fake_fn(io, ctx):
        forward.append(
            (
                ctx.target.login,
                ctx.via.login,
                None if ctx.via.password is None else ctx.via.password.get_secret_value(),
            )
        )
        await io.send(f"become {ctx.target.login}\n")

    async def fake_undo(io, ctx):
        undone.append(
            (
                ctx.target.login,
                ctx.via.login,
                None if ctx.via.password is None else ctx.via.password.get_secret_value(),
            )
        )
        await io.send("leave\n")

    register_login_proxy("cred-scope-term-via", fake_fn, undo=fake_undo, overwrite=True)

    creds = [
        Cred(login="root", password="unix-rootpw"),
        Cred(login="root", password="tn-rootpw", protocols=["telnet"]),
        Cred(login="admin", password="adminpw", proxy="cred-scope-term-via", via="root"),
    ]
    host = UnixHost(
        ip="10.0.0.1",
        element=Element(name="box"),
        creds=creds,
        term="telnet",
        log=LogMode.QUIET,
    )
    host._session_mgr = _mock_session_mgr(
        user="root",
        switch_re=re.compile(r"^\s*become\b(.*)$", re.MULTILINE),
        exit_re=re.compile(r"^\s*leave\s*$", re.MULTILINE),
    )

    async with host.as_user(user="admin"):
        assert forward == [("admin", "root", "tn-rootpw")]

    assert undone == [("admin", "root", "tn-rootpw")]


@pytest.mark.asyncio
@pytest.mark.usefixtures("virtual_clock")
async def test_as_user_undo_survives_cancellation():
    """A cancellation landing while the undo chain runs must not strand the
    session as the switched user: every hop still unwinds and current_user
    is restored (the undo is a shielded compensating action)."""
    from otto.host.unix_host import UnixHost

    host = UnixHost(
        ip="10.0.0.1",
        element=Element(name="box"),
        creds=_MULTI_HOP_CREDS,
        log=LogMode.QUIET,
    )
    mgr = _mock_session_mgr(user="root")

    model_send = mgr.send.side_effect

    async def _yielding_send(*a, **k) -> None:
        # Suspend on every send, so a cancel CAN land mid-undo -- but still
        # feed the model. Replacing the side effect outright would leave the
        # shell frozen as the login user, and the resync's identity check
        # would then fail a switch this test is not about.
        await asyncio.sleep(0)
        await model_send(*a, **k)

    mgr.send.side_effect = _yielding_send
    host._session_mgr = mgr

    inside = asyncio.Event()
    release = asyncio.Event()

    async def body() -> None:
        async with host.as_user(user="mysql"):
            inside.set()
            await release.wait()

    task = asyncio.ensure_future(body())
    await inside.wait()
    task.cancel()  # lands at release.wait(); the finally-undo starts
    await asyncio.sleep(0)
    task.cancel()  # second cancel, mid-undo: must be held by compensate
    with pytest.raises(asyncio.CancelledError):
        await task

    sent = [c.args[0] for c in mgr.send.await_args_list]
    assert sent.count("exit\n") == 2, "the undo chain was torn mid-unwind"
    set_user_calls = [c.args[0] for c in mgr._set_current_user.call_args_list]
    assert set_user_calls == ["mysql", "root"]  # entered as mysql, restored to root


# ---------------------------------------------------------------------------
# Elevation is a resolved strategy, not an assumption
#
# `_elevate` used to build `sudo -S -p ...` for every posix host. BusyBox
# systems frequently ship `su` and no sudo at all, so the mechanism now comes
# from `Userland.elevation` — see
# `docs/superpowers/specs/2026-08-11-busybox-host-support-design.md`.
#
# THE BLAST RADIUS IS EVERY UNIX HOST, not only the BusyBox ones, which is why
# the sudo arm is pinned as an exact string-and-expects tuple rather than by
# "contains sudo": the whole lab elevates through this one function.
# ---------------------------------------------------------------------------

# The sudo construction: `SUDO_PROMPT='otto-sudo-<16 letters/digits>:' sudo
# -S <cmd>`, the command appended raw as sudo's argv tail, and one
# CredentialExpect matching exactly that prompt. Elevating "apt update" on a
# UnixHost with creds admin/secret and user admin gives the tail and answer
# below; elevating "id" on a passwordless, credless LocalHost gives the same
# line shape with no answer at all.
_TODAYS_SUDO_TAIL = "apt update"


def _assert_todays_sudo(elevated: ElevatedCommand) -> None:
    assert _sudo_parts(elevated.command)[1] == _TODAYS_SUDO_TAIL
    assert elevated.expects == [_sudo_answer(elevated.command, "secret", "admin")]


# Two DIFFERENT passwords on purpose. sudo authenticates as the current user
# (admin) and `su` authenticates as the target (root), so a `su` arm that
# reused `_sudo_password()` would send "secret" and these tests would catch it;
# with one shared password they could not tell the two sources apart.
_ADMIN_AND_ROOT = [Cred(login="admin", password="secret"), Cred(login="root", password="rootpw")]


async def _answers_no(cmd: str, **_kwargs: object) -> CommandResult:
    """A ``Userland`` runner on which every probe fails.

    Only ``elevation`` is declared by the helpers below, so the other four
    capabilities really are probed and really do reach this. Answering "no" to
    everything is what makes the declared value the ONLY thing that can decide
    what ``_elevate`` builds: a ``Userland`` that ignored the declaration and
    probed anyway would find neither sudo nor su here and resolve ``"none"``,
    so the sudo and su tests would fail rather than agree with the declaration
    by accident.
    """
    return CommandResult(status=Status.Error, output="", command=cmd, retcode=127)


def _declared_userland(elevation: str, sudo_form: str | None = None) -> Userland:
    """A ``Userland`` declaring *elevation* (and *sudo_form*), deliberately left unresolved."""
    return Userland(UserlandOptions(elevation=elevation, sudo_form=sudo_form), _answers_no)


def _host_wired_to(userland: Userland | None, creds: list[Cred] | None = None, **fields: object):
    """A ``UnixHost`` whose ``_userland()`` hook returns *userland*.

    Production hosts now build their own from ``userland_options``, but that
    route can only produce a resolver in one state — declared, and resolved
    when someone resolves it. These tests need the states production cannot
    hand them directly: ``None``, and a resolver deliberately left unresolved.
    Overriding the hook is how they get one. It has to be a subclass rather
    than an assignment: the hosts are ``@dataclass(slots=True)``, so there is
    nowhere to hang one on an instance. *fields* are further ``UnixHost``
    fields (a ``term``).
    """
    from otto.host.unix_host import UnixHost

    class _Host(UnixHost):
        def _userland(self) -> Userland | None:
            return userland

    return _Host(
        ip="10.0.0.1",
        element=Element(name="box"),
        creds=_ADMIN_AND_ROOT if creds is None else creds,
        log=LogMode.QUIET,
        **fields,
    )


async def _host_with_userland(
    elevation: str, creds: list[Cred] | None = None, sudo_form: str | None = None
):
    """A host carrying a RESOLVED userland that declares *elevation* (and *sudo_form*)."""
    userland = _declared_userland(elevation, sudo_form)
    await userland.resolve()
    return _host_wired_to(userland, creds)


def test_a_host_with_no_userland_builds_todays_exact_sudo_command():
    """The no-resolver default, chosen rather than inherited.

    Not the state of the whole lab any more —
    :class:`~otto.host.unix_host.UnixHost` builds a resolver per host, so its
    answer is measured. ``None`` is now the state of the families that reach
    otto's own machine, :class:`~otto.host.local_host.LocalHost` and
    :class:`~otto.host.docker_host.DockerContainerHost`, which declare no
    ``userland_options`` and do not override the hook. It has to be
    indistinguishable from the pre-change behaviour there, and the direction
    is not symmetric: refusing (or picking ``su``) would break privileged
    operations on those hosts in exchange for nothing, because a host with no
    resolver has told us nothing that contradicts sudo.

    So the answer is sudo, in the exact line shape pinned by
    ``_SUDO_LINE``: only the per-command random prompt varies. The
    password-carrying half needs ``creds``, which the two credless families do
    not have, so it runs on a host wired explicitly to ``None`` — that is the
    same branch of ``_elevate``, reached the only way a creds-carrying host
    can still reach it.
    """
    from otto.host.docker_host import DockerContainerHost
    from otto.host.local_host import LocalHost
    from otto.host.privilege import PosixPrivilege
    from otto.host.unix_host import UnixHost

    unix = _host_wired_to(None, creds=[Cred(login="admin", password="secret")])
    # The premise: this really is the no-resolver path. Without it the tuple
    # below would still pass on a host that had somehow acquired one.
    assert unix._userland() is None
    _assert_todays_sudo(unix._elevate("apt update"))

    # Passwordless, and a host family with no ``creds`` field at all —
    # a production instance of the state above.
    assert LocalHost()._userland() is None
    local = LocalHost()._elevate("id")
    assert _sudo_parts(local.command)[1] == "id"
    assert local.expects == []

    # Docker's is a class-level check because the class needs a live parent
    # host to instantiate. Stated as a three-way split rather than two
    # separate facts: exactly one of the three posix-privilege families
    # overrides the hook, and a second one acquiring a resolver by accident
    # would change what elevation it reaches for without any test naming it.
    assert LocalHost._userland is PosixPrivilege._userland
    assert DockerContainerHost._userland is PosixPrivilege._userland
    assert UnixHost._userland is not PosixPrivilege._userland


@pytest.mark.asyncio
async def test_a_resolved_sudo_userland_builds_the_identical_command():
    """A host that resolved ``sudo`` gets exactly what it got before.

    Same shape as the un-wired test above, deliberately: consulting the
    resolver must not perturb the line by so much as a space, since the
    ``SUDO_PROMPT`` prompt is matched by the answer that types the password
    and the command is appended as sudo's trailing argument list (a shape
    ``otto.host.daemon`` explicitly depends on).
    """
    host = await _host_with_userland("sudo")
    _assert_todays_sudo(host._elevate("apt update"))


@pytest.mark.asyncio
async def test_a_host_without_sudo_elevates_with_su():
    """BusyBox has no sudo at all; ``sudo: not found`` is not an answer."""
    host = await _host_with_userland("su")
    assert host._elevate("id -u") == ElevatedCommand("su -c 'id -u'", [_su_answer("rootpw")])


# An exec's elevation: the password is read on the frame's credential
# descriptor, so the command reads the stdin the exec frame gave it.
_ADMIN = [Cred(login="admin", password="secret")]
_SU_LOGIN = [Cred(login="admin", password="secret"), Cred(login="root", password="secret")]


@pytest.mark.asyncio
async def test_run_s_elevation_is_byte_identical():
    host = await _host_with_userland("sudo", _ADMIN)
    _assert_todays_sudo(host._elevate("apt update"))
    _assert_todays_sudo(host._elevate("apt update", exec_input=None))


@pytest.mark.asyncio
async def test_an_exec_s_password_sudo_validates_on_the_credential_fd_then_runs_non_interactively():
    from otto.host.command_frame import ExecInput

    host = await _host_with_userland("sudo", _ADMIN, "validate")
    e = host._elevate("cat; echo eof", exec_input=ExecInput(stdin_eof=True))
    assert _v_parts(e.command)[1] == "cat; echo eof"
    assert e.expects == [_v_answer(e.command, "secret", "admin")]
    assert e.reads_credential_fd


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("stdin_eof", "inner"), [(True, "exec </dev/null; cat; echo eof"), (False, "cat; echo eof")]
)
async def test_an_exec_s_password_sudo_shell_form_is_one_sudo_call_on_the_whole_string(
    stdin_eof, inner
):
    """``<&3 3<&- SUDO_PROMPT=... sudo -S "${SHELL:-/bin/sh}" -c '<inner>'``, quoted as su's."""
    from otto.host.command_frame import ExecInput

    host = await _host_with_userland("sudo", _ADMIN, "shell")
    e = host._elevate("cat; echo eof", exec_input=ExecInput(stdin_eof=stdin_eof))
    assert _s_parts(e.command)[1] == inner
    assert e.expects == [_v_answer(e.command, "secret", "admin")]
    assert e.reads_credential_fd


@pytest.mark.asyncio
async def test_a_host_with_no_resolver_types_the_shell_form():
    from otto.host.command_frame import ExecInput

    host = _host_wired_to(None, _ADMIN)
    e = host._elevate("id", exec_input=ExecInput(stdin_eof=True))
    assert _s_parts(e.command)[1] == "exec </dev/null; id"


@pytest.mark.asyncio
@pytest.mark.parametrize("form", ["shell", "validate"])
async def test_run_s_elevation_is_the_same_in_either_form(form):
    """``run(sudo=True)`` does not read the form: its line is today's, unchanged."""
    host = await _host_with_userland("sudo", _ADMIN, form)
    _assert_todays_sudo(host._elevate("apt update"))


@pytest.mark.asyncio
async def test_an_undeclared_form_is_not_guessed_by_the_elevation():
    """Unresolved and unprobed, the elevation refuses rather than pick a form."""
    from otto.host.command_frame import ExecInput

    host = await _host_with_userland("sudo", _ADMIN)
    with pytest.raises(RuntimeError, match="resolve_sudo_form"):
        host._elevate("id", exec_input=ExecInput(stdin_eof=True))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("stdin_eof", "inner"), [(True, "exec </dev/null; cat; echo eof"), (False, "cat; echo eof")]
)
async def test_an_exec_s_password_su_reads_the_credential_fd_and_follows_the_one_stdin_decision(
    stdin_eof, inner
):
    import shlex

    from otto.host.command_frame import ExecInput
    from otto.host.identity import ROOT_LOGIN

    host = await _host_with_userland("su", _SU_LOGIN)
    e = host._elevate("cat; echo eof", exec_input=ExecInput(stdin_eof=stdin_eof))
    assert e.command == f"<&3 3<&- su -c {shlex.quote(inner)}"
    assert [x.user for x in e.expects] == [ROOT_LOGIN]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("mechanism", "form", "line"),
    [
        ("sudo", "validate", None),
        ("sudo", "shell", "\"${SHELL:-/bin/sh}\" -c 'exec </dev/null; apt update'"),
        ("su", None, "su -c 'apt update'"),
    ],
)
async def test_an_exec_s_passwordless_elevation_keeps_its_form_s_meaning(mechanism, form, line):
    """No password: ``validate`` is ``run``'s line, ``shell`` is still one session-shell call."""
    from otto.host.command_frame import ExecInput

    host = await _host_with_userland(mechanism, [Cred(login="admin")], form)
    e = host._elevate("apt update", exec_input=ExecInput(stdin_eof=True))
    assert (e.expects, e.reads_credential_fd) == ([], False)
    if mechanism == "su":
        assert e.command == line
    elif form == "validate":
        assert _sudo_parts(e.command)[1] == "apt update"
    else:
        assert _sudo_parts(e.command)[1] == line


@pytest.mark.asyncio
async def test_an_exec_s_password_elevation_refuses_a_frame_that_keeps_no_credential_fd():
    from otto.host.command_frame import ExecInput, RawFrame
    from otto.host.host import BaseHost

    userland = _declared_userland("sudo", "shell")
    await userland.resolve()
    host = _host_wired_to(userland, _ADMIN, command_frame=RawFrame())
    with pytest.raises(RuntimeError, match="fd 3"):
        host._elevate("id", exec_input=ExecInput(stdin_eof=True))
    # run's form needs no descriptor, so it is still built there.
    assert host._elevate("id").expects != []
    # A host that cannot elevate refuses with exec_input as without it.
    with pytest.raises(RuntimeError):
        BaseHost._elevate(host, "id", exec_input=ExecInput(stdin_eof=True))


@pytest.mark.parametrize(
    ("mechanism", "creds", "user", "expected"),
    [
        ("su", [Cred(login="root")], None, True),
        ("sudo", [Cred(login="root")], None, True),
        ("su", _ADMIN_AND_ROOT, None, True),
        ("sudo", _ADMIN_AND_ROOT, None, True),
        ("su", [Cred(login="admin", password="secret")], None, False),
        ("sudo", [Cred(login="admin"), Cred(login="root", password="rootpw")], None, False),
        ("none", [Cred(login="root")], None, False),
        ("none", _ADMIN_AND_ROOT, None, False),
        # `user=` is who acts, not the session: a root session switching to
        # admin needs su's password, and has none ...
        ("su", [Cred(login="root"), Cred(login="admin")], "admin", False),
        # ... and an admin session switching to root needs none at all.
        ("sudo", [Cred(login="admin"), Cred(login="root")], "root", True),
    ],
    ids=[
        "root-su",
        "root-sudo",
        "user-su-root-pw",
        "user-sudo-pw",
        "user-su-no-root-cred",
        "user-sudo-no-pw",
        "root-none",
        "user-none",
        "root-session-as-admin-su-no-pw",
        "admin-session-as-root-sudo",
    ],
)
def test_a_session_can_elevate_as_root_or_with_the_prompts_password(
    mechanism, creds, user, expected
):
    """Root needs no password; anyone else needs the one *mechanism*'s prompt asks for.

    The root cases carry no password at all, so only the root check can pass
    them: ``_elevation_password`` is None for both (su never asks root, and
    root's cred holds nothing for sudo to type). Mutation: answer "can
    elevate" with ``_elevation_password(...) is not None`` and ``root-su`` and
    ``root-sudo`` go red; drop the password half and the ``user-*-pw`` cases
    do; drop the mechanism check and ``root-none`` does.
    """
    host = _host_wired_to(None, creds)
    assert host._can_elevate(mechanism, user) is expected


@pytest.mark.parametrize("mechanism", ["none", "doas"])
def test_the_elevation_password_refuses_a_mechanism_with_no_prompt(mechanism):
    """No prompt means no answer to choose; reading it as su would type root's password."""
    host = _host_wired_to(None, _ADMIN_AND_ROOT)
    with pytest.raises(ValueError, match=mechanism):
        host._elevation_password(mechanism)


@pytest.mark.asyncio
async def test_su_quotes_the_command_into_one_word():
    """``su -c`` takes ONE argument, so the command has to survive as one word.

    Unlike sudo, which takes an argv tail. A multi-word command spliced in
    unquoted hands ``su`` its first word and leaves the rest to the CALLING
    shell — for a redirect or a ``;`` that is a different command running at a
    different privilege, not an error anyone would notice.
    """
    host = await _host_with_userland("su")
    wrapped = host._elevate("sh -c 'echo hi' > /root/out; id").command
    assert wrapped == """su -c 'sh -c '"'"'echo hi'"'"' > /root/out; id'"""


@pytest.mark.asyncio
async def test_su_sends_no_password_when_no_root_cred_is_declared():
    """Passwordless ``su`` is a real configuration and must not invent a prompt.

    Also the discriminator for WHICH password ``su`` uses: admin's is right
    here in the cred list, so an arm that reused ``_sudo_password()`` would
    produce an expect instead of an empty list.
    """
    host = await _host_with_userland("su", [Cred(login="admin", password="secret")])
    assert host._elevate("id -u") == ElevatedCommand("su -c 'id -u'", [])


@pytest.mark.asyncio
async def test_su_answers_the_prompt_with_the_target_creds_password_not_the_chains():
    """A chain on the root cred changes the HOPS, never whose password su asks for.

    ``perform_switch`` resolves a chain by running each hop and then answers the
    FINAL hop's prompt with that hop's own password (``_su_proxy`` reads
    ``ctx.target.password``). ``_su_cred`` matches on that point and only
    that point: root's password, not the directly-loginable account's.

    ``proxy="su"`` IS THE DISCRIMINATOR, not ``via``, and the distinction is the
    whole test. ``resolve_chain``'s hop loop is ``while cred.proxy is not
    None``, so a cred carrying ``via`` alone collapses to a plain ``cred_for``
    lookup and returns root either way — this test carried exactly that fixture
    at first and could not fail under the swap it is named for. With ``proxy``
    set, ``resolve_chain`` walks to ``admin`` and a swapped implementation
    returns ``"secret"``.

    What the one-shot form cannot replay is a chain of MORE than one hop from
    the current user; this one-hop ``proxy="su"`` shape is precisely what
    ``su -c`` already does. See ``_su_cred`` for what is and is not served.
    """
    host = await _host_with_userland(
        "su",
        [
            Cred(login="admin", password="secret"),
            Cred(login="root", password="rootpw", proxy="su", via="admin"),
        ],
    )
    assert host._elevate("id -u") == ElevatedCommand("su -c 'id -u'", [_su_answer("rootpw")])


@pytest.mark.asyncio
async def test_a_host_with_neither_refuses_rather_than_guessing():
    """Emitting a command that cannot work produces a confusing failure far
    from its cause; refusing names the cause at the call site."""
    host = await _host_with_userland("none")
    with pytest.raises(UnsupportedOnUserlandError, match="elevation") as excinfo:
        host._elevate("id -u")
    message = str(excinfo.value)
    assert "id -u" in message, f"the refusal does not say what was refused: {message}"
    assert host.name in message, f"the refusal does not say which host: {message}"


@pytest.mark.asyncio
async def test_exec_as_another_user_answers_sudo_with_that_users_password():
    """``exec(user=X, sudo=True)`` switches FIRST and elevates AS X (spec §4.2).

    The command runs on a pooled session switched to X, where ``sudo -S``
    prompts for X's password — not the login user's. Two different passwords
    on purpose: an elevation that read ``current_user`` (the default session's
    identity, still ``admin``) would type ``adminpw`` and be rejected.
    """
    host = _host_wired_to(
        None,
        creds=[Cred(login="admin", password="adminpw"), Cred(login="alice", password="alicepw")],
    )
    seen: list[dict] = []

    async def _record(cmd, timeout, log=LogMode.NORMAL, user=None, **kw):
        seen.append({"cmd": cmd, "user": user, "expects": kw.get("expects")})
        return CommandResult(status=Status.Success, output="", command=cmd, retcode=0)

    host._exec_one = _record

    await host.exec("id", sudo=True, user="alice")
    assert seen[-1]["user"] == "alice"
    assert seen[-1]["expects"] == [_v_answer(seen[-1]["cmd"], "alicepw", "alice")]

    # No user: the ambient/login identity still answers, exactly as `run` does.
    await host.exec("id", sudo=True)
    assert seen[-1]["user"] is None
    assert seen[-1]["expects"] == [_v_answer(seen[-1]["cmd"], "adminpw", "admin")]


def _declared_elevations() -> set[str]:
    """The ``elevation`` vocabulary, read from the boundary spec that owns it.

    Derived rather than hand-listed so a fourth spelling accepted in lab data
    cannot reach ``_elevate`` without a branch — that failure would otherwise
    be a live host silently taking whichever arm the fallthrough happens to be.
    """
    annotation = UserlandOptionsSpec.model_fields["elevation"].annotation
    return {
        member
        for arg in get_args(annotation)
        for member in get_args(arg)
        if isinstance(member, str)
    }


@pytest.mark.asyncio
async def test_every_declared_elevation_is_handled_explicitly():
    """Each member of the vocabulary either builds its own command or refuses."""
    vocabulary = _declared_elevations()
    assert vocabulary == {"sudo", "su", "none"}, (
        f"the elevation vocabulary moved to {sorted(vocabulary)} — enrol the new "
        "member in `_elevate` and in the expectations below"
    )

    built: dict[str, str] = {}
    refused: set[str] = set()
    for member in sorted(vocabulary):
        host = await _host_with_userland(member)
        try:
            wrapped = host._elevate("id -u").command
        except UnsupportedOnUserlandError:
            refused.add(member)
        else:
            built[member] = wrapped

    # `built` is not asserted against a list of its own: every member either
    # builds or refuses, so `built == vocabulary - refused` is already fixed by
    # the two assertions above and such a line could never fail. What is NOT
    # fixed by them is whether each member builds ITS OWN mechanism.
    assert refused == {"none"}, f"refusals are {sorted(refused)}, expected just 'none'"
    # The first word that is not an environment assignment is what runs.
    mismatched = {
        m: cmd
        for m, cmd in built.items()
        if next(w for w in cmd.split() if not re.match(r"[A-Z_]+=", w)) != m
    }
    assert not mismatched, (
        f"these elevations build a command that invokes something else: {mismatched}"
    )


def _capture_every_run_one():
    """Record EVERY command reaching ``_run_one``, not just the last one.

    ``_capture_run_one`` above keeps one command, which is enough for a single
    call and blind for a sequence: ``run()`` has two ``_apply_sudo`` sites and
    a test that only ever passes a string exercises one of them.
    """
    seen: list[str] = []

    async def fake_run_one(
        cmd,
        expects=None,
        timeout=None,
        log=LogMode.NORMAL,
        user=None,
        exec_escapes=False,
        owned=False,
    ):
        seen.append(cmd)
        return CommandResult(status=Status.Success, output="", command=cmd, retcode=0)

    return seen, fake_run_one


@pytest.mark.parametrize(
    ("cmds", "expected"),
    [
        ("id -u", ["su -c 'id -u'"]),
        (["id -u", "id -g"], ["su -c 'id -u'", "su -c 'id -g'"]),
    ],
    ids=["single", "sequence"],
)
@pytest.mark.asyncio
async def test_running_with_sudo_resolves_the_userland_before_reading_it(cmds, expected):
    """Where resolution happens, made explicit — the answer is ``run()``.

    Every ``Userland`` capability raises when read before ``resolve()`` has
    been awaited, and ``_elevate`` is synchronous, so it cannot resolve on
    demand. Catching that and falling back to sudo would be the tempting fix
    and the worst available one: on a host with no sudo the fallback LOOKS like
    it worked, and the real failure surfaces later as ``sudo: not found``.

    So ``run()`` awaits ``_prepare_elevation()`` whenever ``sudo=True``, ahead
    of BOTH ``_apply_sudo`` call sites. The ``raises`` below states the
    premise: without it, a userland that arrived already resolved would green
    this test while proving nothing.

    BOTH SHAPES, and the sequence one is not padding. ``run()`` rewrites
    commands in two places — once for a single command and once for a list —
    and a resolution moved into the single-command arm satisfies a
    string-only test and every lexical source check, while
    ``run([...], sudo=True)`` on a wired host raises. Measured: that mutant
    was 32/32 green here before this parametrization existed.
    """
    host = _host_wired_to(_declared_userland("su"))
    with pytest.raises(RuntimeError, match="elevation read before resolve"):
        host._elevate("id -u")

    seen, fake = _capture_every_run_one()
    with patch.object(host, "_run_one", new=fake):
        await host.run(cmds, sudo=True)
    assert seen == expected


def test_every_elevation_rewrite_is_dominated_by_a_resolution():
    """...and the resolution reaches every rewrite, checked against the source.

    The behavioural guard above proves both call paths resolve; this proves no
    OTHER path skips it. A third ``_apply_sudo`` site added to a method that
    never awaits ``_prepare_elevation`` would pass that one and raise on a real
    host at the moment a privileged command was due to run.

    **Statement position, not line number.** An earlier version compared
    ``lineno``s, which made it branch-blind: an await inside the
    single-command arm is lexically above the sequence arm's rewrite, so the
    numbers checked out while the list path raised. What is required instead is
    that the await sit in a top-level statement of the enclosing function that
    comes STRICTLY BEFORE the top-level statement holding the rewrite — so a
    resolution buried in the same branch as one rewrite cannot vouch for the
    other. That is a structural proxy for dominance, not dominance itself: it
    cannot see the ``if sudo:`` condition, which is why the behavioural pair
    above exists.

    Awaits inside a nested function do not count either. A resolution defined
    early in a closure and called late is textually reassuring and executes
    whenever the closure does, which is not the same thing.
    """
    tree = ast.parse(inspect.getsource(host_module))
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}

    def _enclosing_function(node):
        while node in parents:
            node = parents[node]
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                return node
        return None

    def _statement_index(fn, node) -> int | None:
        """Index in *fn*'s own body of the top-level statement holding *node*.

        ``None`` for a node with no enclosing function at all. That case still
        fails the assertion below — a module-level rewrite has nothing that
        could resolve for it — but it must fail there and not as an
        ``AttributeError`` on ``None.body``, which reports a broken test rather
        than the real finding.
        """
        if fn is None:
            return None
        for i, stmt in enumerate(fn.body):
            if any(n is node for n in ast.walk(stmt)):
                return i
        return None

    def _calls_to(name: str, *, awaited: bool) -> list[ast.Call]:
        found = []
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            if not (isinstance(node.func, ast.Attribute) and node.func.attr == name):
                continue
            if awaited and not isinstance(parents.get(node), ast.Await):
                continue
            found.append(node)
        return found

    rewrites = _calls_to("_apply_sudo", awaited=False)
    assert rewrites, (
        "no `_apply_sudo` call found in otto.host.host — this query has rotted "
        "and would pass on anything"
    )
    # ``awaited=True`` rather than mere presence: `self._prepare_elevation()`
    # without the await builds a coroutine, resolves nothing, and would satisfy
    # a check that only looked for the name — so dropping the await empties
    # this list and every rewrite lands in `undominated` below. No separate
    # "there is at least one resolution" assertion, deliberately: with
    # `rewrites` already proven non-empty, an empty `resolutions` cannot
    # produce an empty `undominated`, so such a line could never be the one
    # that fails.
    resolutions = [
        *_calls_to("_prepare_elevation", awaited=True),
        *_calls_to("_prepare_exec_elevation", awaited=True),
    ]

    undominated = []
    for call in rewrites:
        fn = _enclosing_function(call)
        here = _statement_index(fn, call)
        dominated = False
        for res in resolutions:
            if here is None or _enclosing_function(res) is not fn:
                continue
            there = _statement_index(fn, res)
            if there is not None and there < here:
                dominated = True
                break
        if not dominated:
            undominated.append(f"{getattr(fn, 'name', '<module>')}:{call.lineno}")
    assert not undominated, (
        f"{undominated} rewrites a command through `_apply_sudo` with no awaited "
        "`_prepare_elevation` in a strictly earlier top-level statement of the "
        "same function. A resolution sharing a branch with one rewrite does not "
        "reach the other; without it the synchronous read in `_elevate` raises."
    )


# ---------------------------------------------------------------------------
# A refusal must stay a refusal
#
# `_elevate` raises rather than falling back BECAUSE a silent success on a
# privilege path looks like it worked. That argument is worth nothing if the
# caller then converts the loud failure into a quiet one, which is exactly what
# a broad `except Exception` around an elevated command does.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_refusal_is_not_swallowed_into_a_successful_reboot():
    """``reboot()`` on a host that cannot elevate must not report success.

    ``_soft_reboot`` wraps its ``run("reboot", sudo=True)`` in a broad handler
    on purpose — issuing a reboot races the connection teardown, and that
    disconnect is expected rather than a failure. But the same handler used to
    catch the elevation refusal and return ``Status.Success``, with the command
    never issued and ``wait=False`` by default meaning nothing downstream ever
    arbitrated. Measured before the fix: ``Status.Success ''``.

    A host otto never rebooted, reported as rebooted, is strictly worse than
    the ``sudo: not found`` this whole change exists to replace.
    """
    from otto.host.unix_host import UnixHost

    userland = _declared_userland("none")
    await userland.resolve()

    class _Host(UnixHost):
        def _userland(self) -> Userland | None:
            return userland

    host = _Host(
        ip="10.0.0.1",
        element=Element(name="box"),
        creds=[Cred(login="admin", password="secret")],
        log=LogMode.QUIET,
    )
    issued: list[str] = []

    async def fake_run_one(
        cmd,
        expects=None,
        timeout=None,
        log=LogMode.NORMAL,
        user=None,
        exec_escapes=False,
        owned=False,
    ):
        issued.append(cmd)
        return CommandResult(status=Status.Success, output="", command=cmd, retcode=0)

    with (
        patch.object(host, "_run_one", new=fake_run_one),
        pytest.raises(UnsupportedOnUserlandError, match="elevation"),
    ):
        await host.reboot()
    assert issued == [], f"a host that cannot elevate still issued {issued}"


_CATCHES_THE_REFUSAL = frozenset(
    {
        # `UnsupportedOnUserlandError` is `(OttoError, RuntimeError)`, so each of
        # these names a handler that would swallow it. `OSError` and
        # `ConnectionError` deliberately do not appear: `otto.host.errors.root_run`
        # catches exactly those, which is why it is already correct.
        "BaseException",
        "Exception",
        "RuntimeError",
        "OttoError",
        "UnsupportedOnUserlandError",
    }
)


def _elevated_call_sites(tree: ast.Module) -> list[ast.Call]:
    """Every call passing a non-``False`` ``sudo=`` keyword."""
    sites = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        for keyword in node.keywords:
            if keyword.arg != "sudo":
                continue
            declined = isinstance(keyword.value, ast.Constant) and keyword.value.value in (
                False,
                None,
            )
            if not declined:
                sites.append(node)
    return sites


def test_no_elevated_command_sits_inside_a_handler_that_swallows_the_refusal():
    """Swept from source, so a new elevated call site is enrolled by existing.

    The behavioural test above pins the one site that was wrong. This is the
    completeness half: `_elevate` refuses loudly, and that is only worth
    anything while every caller lets the refusal past. A broad
    ``except Exception`` around ``run(..., sudo=True)`` that returns a Result
    turns "otto knew this could not work" into "it worked", which is the
    failure mode the refusal was chosen to avoid.

    A broad handler is still allowed — the reboot disconnect race needs one —
    provided an EARLIER handler on the same ``try`` re-raises the refusal.
    ``contextlib.suppress`` with a broad argument is checked too and has no
    such escape: there is nowhere in a ``suppress`` block to re-raise from, so
    the only fix there is to narrow the argument. It is worth checking because
    it is this repository's idiomatic swallow — 24 broad uses under ``src/otto`` —
    and it leaves no ``ast.Try`` node for a handler-only sweep to find.

    **WHAT THIS DOES NOT SEE, so that it is not read as complete.** The sweep
    is intraprocedural and keys on the ``sudo=`` literal. A helper that holds
    the literal and is called from elsewhere hides its callers' handlers from
    this query — ``otto.host.errors.root_run`` is exactly that shape, reached
    through ``otto.link.manage._root_run`` (19 call sites) and
    ``otto.check.fingerprint.check_root_run``, none of which are examined
    here. Those were checked by hand against this guard's own rule during
    review and none swallows the refusal; ``root_run`` itself catches only
    ``(OSError, ConnectionError)``, which is why it does not appear below.
    Re-check by hand when a new indirection like it appears, or teach this
    sweep to follow one hop.
    """
    from tests._fixtures.paths import CHECKOUT_ROOT

    src = CHECKOUT_ROOT / "src" / "otto"
    offenders: list[str] = []
    files_with_sites: set[str] = set()

    def _broadly_suppresses(node: ast.AST) -> bool:
        """True for ``with suppress(Exception)``-style context managers."""
        items = getattr(node, "items", [])
        for item in items:
            call = item.context_expr
            if not isinstance(call, ast.Call):
                continue
            func = call.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if name != "suppress":
                continue
            caught = {n.id for arg in call.args for n in ast.walk(arg) if isinstance(n, ast.Name)}
            if caught & _CATCHES_THE_REFUSAL:
                return True
        return False

    for py in sorted(src.rglob("*.py")):
        tree = ast.parse(py.read_text(encoding="utf-8"))
        sites = _elevated_call_sites(tree)
        if not sites:
            continue
        rel = str(py.relative_to(src))
        files_with_sites.add(rel)
        parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
        for site in sites:
            node = site
            while node in parents:
                node = parents[node]
                if isinstance(node, (ast.With, ast.AsyncWith)) and _broadly_suppresses(node):
                    offenders.append(f"{rel}:{site.lineno} (suppressed at line {node.lineno})")
                    continue
                if not isinstance(node, ast.Try):
                    continue
                guarded = False
                for handler in node.handlers:
                    # A bare `except:` names nothing and catches everything.
                    names = (
                        {n.id for n in ast.walk(handler.type) if isinstance(n, ast.Name)}
                        if handler.type is not None
                        else {"BaseException"}
                    )
                    if not names & _CATCHES_THE_REFUSAL:
                        continue
                    if any(isinstance(n, ast.Raise) and n.exc is None for n in handler.body):
                        guarded = True
                    elif not guarded:
                        offenders.append(f"{rel}:{site.lineno} (handler at line {handler.lineno})")

    assert {"host/unix_host.py", "host/errors.py"} <= files_with_sites, (
        f"the elevated-call-site query found sites only in {sorted(files_with_sites)} — "
        "it has rotted and would pass on anything"
    )
    assert not offenders, (
        f"{offenders} runs an elevated command inside a handler (or a "
        "`contextlib.suppress`) that catches UnsupportedOnUserlandError without "
        "re-raising it. A host that cannot elevate would be reported as having "
        "succeeded. Add an explicit `except UnsupportedOnUserlandError: raise` "
        "above the broad handler, or narrow it to the exceptions it actually "
        "means — a `suppress` has only the second option."
    )


class _SwitchedShell:
    """The default session's stand-in: alive until the stop gives up on it."""

    def __init__(self, user: str) -> None:
        self.alive = True
        self.current_user = user

    def stamp_user(self, login: str) -> None:
        self.current_user = login


@pytest.mark.asyncio
async def test_the_undo_of_a_switch_whose_session_a_cancel_left_dead_types_nothing(
    unix_host_ssh, monkeypatch
):
    """The switch died with its session: no `exit` is typed, no session is opened for it."""
    host = unix_host_ssh
    mgr = host._live_session_mgr()
    shell = _SwitchedShell("user")
    mgr._session = shell  # ty: ignore[invalid-assignment]

    async def switch(user: str, password: object) -> list[Cred]:
        shell.stamp_user(user)
        return [Cred(login=user, proxy="su", via="user")]

    typed: list[str] = []

    async def send(text: object, **kw: object) -> None:
        typed.append(str(text))

    async def ensure_session() -> None:
        raise AssertionError("the undo must not open a session")

    monkeypatch.setattr(host, "_switch_default_session", switch)
    monkeypatch.setattr(mgr, "send", send)
    monkeypatch.setattr(mgr, "_ensure_session", ensure_session)

    async def cancelled_block() -> None:
        async with host.as_user(user="root"):
            shell.alive = False  # the cancelled command's stop could not confirm the shell
            raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await cancelled_block()
    assert typed == []
    assert shell.current_user == "user"


# --- The shell a host-level switch starts reads a typed line as a script line (#1346) ---


def _resyncs(sent: list) -> list[str]:
    """The resync probes among *sent*: the lines the switched shell is told first."""
    return [s for s in (reveal(t) for t in sent) if is_resync(s)]


@pytest.mark.parametrize("shell_history", [True, False])
@pytest.mark.asyncio
@pytest.mark.usefixtures("virtual_clock")
async def test_a_host_switch_and_its_undo_tell_the_new_shell_the_session_s_prefix(shell_history):
    """``switch_user``'s resync and ``as_user``'s undo resync carry the session's own prefix.

    No fixture runs a real shell behind a ``UnixHost``'s switch (the switch is
    typed through a :class:`ShellModel` here), so this pins the prefix the
    host hands to ``switch_and_stamp`` and the undo; the pty tests prove the
    prefix itself on real shells.
    """
    from otto.host.command_frame import BashFrame
    from otto.host.unix_host import UnixHost

    host = UnixHost(
        ip="10.0.0.1",
        element=Element(name="box"),
        creds=[Cred(login="admin", password="secret"), Cred(login="root", password="rootpw")],
        shell_history=shell_history,
    )
    host._session_mgr = _mock_session_mgr()
    async with host.as_user(user="root"):
        pass
    await host.switch_user(user="root")
    probes = _resyncs([c.args[0] for c in host._session_mgr.send.await_args_list])
    assert len(probes) == 3, probes  # as_user's switch, its undo, switch_user
    assert all(BashFrame().script_parsing() in p for p in probes), probes


@pytest.mark.parametrize("frames", ["none", "raw-landing"])
@pytest.mark.parametrize("shell_history", [True, False])
def test_the_host_and_its_session_manager_give_a_new_shell_one_prefix(shell_history, frames):
    """The host-level switch and a session's switch tell the new shell one prefix (#1346).

    The session is in the frame the manager's sessions are in once open; on
    a raw-landing host that is the bash command frame, so both must give
    bash's statements, never the raw landing's empty prefix.
    """
    from otto.host.command_frame import BashFrame, RawFrame, shell_prefix
    from otto.host.unix_host import UnixHost
    from tests._fixtures.dialect_shell import DialectSession, DialectShell

    kw = {"landing_frame": RawFrame(), "command_frame": BashFrame()} if frames != "none" else {}
    host = UnixHost(
        ip="10.0.0.1",
        element=Element(name="box"),
        creds=[Cred(login="admin", password="secret")],
        shell_history=shell_history,
        **kw,
    )
    session = DialectSession(
        DialectShell(),
        command_frame=host._live_session_mgr()._target_frame(),
        shell_history=shell_history,
    )
    assert host._shell_prefix() == session._new_shell_prefix()
    assert host._shell_prefix() == shell_prefix(BashFrame(), shell_history=shell_history)


# ── elevation_usable: may a fallback do root work here? (#1895) ──────────


@pytest.mark.asyncio
async def test_elevation_is_usable_with_the_password_the_prompt_asks_for(monkeypatch):
    """A resolved sudo and the login's password: usable, with nothing measured."""
    from otto.host import elevated_transfer, privilege

    measured = AsyncMock()
    monkeypatch.setattr(elevated_transfer, "sudo_usable", measured)
    host = _host_wired_to(_declared_userland("sudo"), [Cred(login="admin", password="secret")])

    assert await privilege.elevation_usable(host) is True
    measured.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("verdict", [True, "`sudo -n true` it exited 1 (no password held)"])
async def test_sudo_with_no_password_held_is_measured_once(monkeypatch, verdict):
    """Passwordless sudo is the transfers' measurement (``sudo_usable``), not a second one."""
    from otto.host import elevated_transfer, privilege

    measured = AsyncMock(return_value=verdict)
    monkeypatch.setattr(elevated_transfer, "sudo_usable", measured)
    host = _host_wired_to(_declared_userland("sudo"), [Cred(login="admin")])

    assert await privilege.elevation_usable(host) == verdict
    measured.assert_awaited_once_with(host)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("elevation", "said"),
    [("su", "no root cred with a password to answer su"), ("none", "neither sudo nor su")],
)
async def test_a_host_that_cannot_elevate_says_why(elevation, said):
    from otto.host import privilege

    host = _host_wired_to(_declared_userland(elevation), [Cred(login="admin", password="pw")])

    verdict = await privilege.elevation_usable(host)

    assert verdict is not True
    assert said in verdict


@pytest.mark.asyncio
async def test_a_root_session_needs_no_elevation():
    from otto.host import privilege

    host = _host_wired_to(_declared_userland("none"), [Cred(login="root")])

    assert await privilege.elevation_usable(host) is True
