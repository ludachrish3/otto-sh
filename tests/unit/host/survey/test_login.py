"""The login tier: one real login per (protocol, port) on a throwaway copy of the host.

The copy is the sanctioned `dataclasses.replace` seam: it re-runs
`__post_init__`, so it owns a fresh ConnectionManager and the ORIGINAL host's
sessions are never touched. Wire failures are classified, never guessed.
"""

import asyncio
import subprocess
import sys

import asyncssh
import pytest

from otto.host.command_frame import ZephyrFrame
from otto.host.connections import ConnectionManager
from otto.host.element import Element
from otto.host.embedded_host import EmbeddedHost
from otto.host.errors import HostKeyRefusal, HostKeyRefusedError, SessionSetupError
from otto.host.login_proxy import Cred, LoginProxyError
from otto.host.options import FtpOptions, SshOptions, TelnetOptions
from otto.host.survey.login import (
    LoginOutcome,
    _raised_by_asyncssh,
    attempt_console_open,
    attempt_ftp_login,
    attempt_term_login,
    classify_login_error,
    host_copy_on_port,
)
from otto.host.transport import HopTransportTornDownError
from otto.host.unix_host import UnixHost
from otto.logger.mode import LogMode
from tests._fixtures.clock import LONG_DEADLINE
from tests.unit.host._session_feed import running_at

_CREDS = [
    Cred(login="admin", password="pw"),
    Cred(login="ftpuser", password="pw2", protocols=["ftp"]),
]


def _host(**extra):
    """A host whose declared ports differ from every port the tests attempt on."""
    extra.setdefault("ssh_options", SshOptions(port=22))
    extra.setdefault("telnet_options", TelnetOptions(port=23))
    extra.setdefault("ftp_options", FtpOptions(port=21))
    extra.setdefault("creds", list(_CREDS))
    return UnixHost(
        ip="127.0.0.1",
        element=Element(name="u1"),
        name="u1",
        valid_terms=["ssh", "telnet"],
        valid_transfers=["scp", "ftp"],
        log=LogMode.QUIET,
        **extra,
    )


def test_the_copy_changes_only_the_named_port_and_leaves_the_original_alone():
    """Mutation: mutate the host in place and the original's port moves."""
    host = _host()
    copy = host_copy_on_port(host, "ssh", 2222, login=None)
    assert copy.term == "ssh"
    assert copy.valid_terms == ["ssh"]
    assert copy.ssh_options.port == 2222
    assert host.ssh_options.port == 22
    assert copy.connections is not host.connections
    assert copy.creds == host.creds


def test_a_telnet_copy_switches_the_term():
    copy = host_copy_on_port(_host(), "telnet", 2323, login=None)
    assert copy.term == "telnet"
    assert copy.telnet_options.port == 2323
    assert copy.valid_terms == ["telnet"]


@pytest.mark.parametrize("accepts", [False, True])
@pytest.mark.parametrize("port", [23, 2323])
@pytest.mark.asyncio
async def test_an_attempt_of_the_survey_never_answers_output(monkeypatch, port, accepts):
    """A wrong value would spoil the attempt, at the declared port too, before it is measured.

    Both ways a survey logs in to a telnet port, read where the connection is opened.
    """
    dialled: list[TelnetOptions] = []

    async def telnet(self):
        dialled.append(self.telnet_options)
        raise ConnectionRefusedError

    monkeypatch.setattr(ConnectionManager, "telnet", telnet)
    host = _host(telnet_options=TelnetOptions(port=23, accepts_iac_nop=accepts, cols=99))
    embedded = EmbeddedHost(
        element=Element(name="z1"),
        ip="127.0.0.1",
        creds=[],
        command_frame=ZephyrFrame(),
        telnet_options=TelnetOptions(port=23, accepts_iac_nop=accepts, cols=99),
        log=LogMode.QUIET,
    )
    await attempt_term_login(host, "telnet", port, login=None, timeout=5.0)
    by_login = len(dialled)
    await attempt_console_open(embedded, port, timeout=5.0)
    assert 0 < by_login < len(dialled)
    assert {(o.port, o.accepts_iac_nop, o.cols) for o in dialled} == {(port, False, 99)}
    assert host.telnet_options.accepts_iac_nop is accepts


def test_an_ftp_copy_keeps_the_term_and_pins_the_transfer():
    host = _host()
    copy = host_copy_on_port(host, "ftp", 2121, login=None)
    assert copy.term == host.term
    assert copy.transfer == "ftp"
    assert copy.valid_transfers == ["ftp"]
    assert copy.ftp_options.port == 2121


def test_a_named_login_moves_its_cred_to_the_front():
    """Mutation: append instead of prepend and default_login keeps picking admin."""
    copy = host_copy_on_port(_host(), "ftp", 21, login="ftpuser")
    assert [c.login for c in copy.creds] == ["ftpuser", "admin"]
    assert copy.connections.login_target_for(protocol="ftp") == "ftpuser"


def test_an_unknown_login_is_refused_by_name():
    with pytest.raises(LoginProxyError, match="no cred for login 'ghost'"):
        host_copy_on_port(_host(), "ssh", 22, login="ghost")


@pytest.mark.parametrize(
    ("exc", "state", "needle"),
    [
        (asyncssh.PermissionDenied("Permission denied"), "login-failed", "permission denied"),
        # Host-key failures are judged once, at the connect seam, which raises
        # HostKeyRefusedError (its message is the row); a failed key exchange
        # is not a key matter and is not labelled one.
        (
            HostKeyRefusedError(
                host_id="u1",
                address="10.0.0.1",
                path="/kh",
                reason="Host key is not trusted",
                kind=HostKeyRefusal.CHANGED,
            ),
            "login-failed",
            "otto host u1 forget-key",
        ),
        (
            asyncssh.KeyExchangeFailed("No matching key exchange algorithm"),
            "login-failed",
            "KeyExchangeFailed: No matching key exchange algorithm",
        ),
        (LoginProxyError("u1: ftp login refused for 'admin' (530)"), "login-failed", "530"),
        (ConnectionRefusedError(111, "Connection refused"), "closed", "refused"),
        (asyncio.TimeoutError(), "timeout", ""),
        (OSError(113, "No route to host"), "not-checkable", "No route to host"),
        # The exact exception ShellSession._fail_init raises when a transport
        # connects but no prompt ever arrives -- a bare builtin ConnectionError,
        # which is an OSError: the login tier must NOT read it as unreachable.
        (
            ConnectionError(
                "shell never became ready after open -- the transport connected but "
                "the shell never reached a prompt; the shell may never have started, "
                "or the login never completed (e.g. bad credentials)"
            ),
            "login-failed",
            "shell never became ready after open",
        ),
        (ValueError("no login tier for 'http'"), "login-failed", "ValueError"),
    ],
)
def test_wire_failures_classify_without_guessing(exc, state, needle):
    """Mutation: map OSError to closed and an unroutable host reads as dead."""
    out = classify_login_error(exc, who="login 'admin'")
    assert out.state == state
    assert needle in out.detail


def test_a_wrapped_permission_denial_is_still_login_failed():
    """Mutation: classify only the outermost and a wrapped denial reads not-checkable.

    ``SessionSetupError`` is an ``OSError`` subclass (``OttoError,
    ConnectionError``), so an outermost-only classifier folds a refused
    password into the unroutable-host arm.
    """
    wrapped = SessionSetupError("u1: shell never came up")
    wrapped.__cause__ = asyncssh.PermissionDenied("Permission denied")
    out = classify_login_error(wrapped, who="login 'admin'")
    assert out == LoginOutcome(state="login-failed", detail="login 'admin': permission denied")


@pytest.mark.parametrize(
    ("code", "reason", "state", "detail"),
    [
        (
            asyncssh.OPEN_CONNECT_FAILED,
            "Connect failed",
            "closed",
            "connection refused (via hop)",
        ),
        (
            asyncssh.OPEN_ADMINISTRATIVELY_PROHIBITED,
            "open failed",
            "not-checkable",
            "hop forbids port forwarding: open failed",
        ),
        (
            asyncssh.OPEN_RESOURCE_SHORTAGE,
            "out of channels",
            "not-checkable",
            "out of channels",
        ),
    ],
)
def test_a_hop_forward_failure_is_read_from_its_open_code(code, reason, state, detail):
    """On a hopped host a dead port never reaches a socket: the hop refuses the forward.

    Mutation: leave ChannelOpenError to the catch-all and every closed port on
    a hopped host reads login-failed -- a fabricated verdict for a port that
    nothing is listening on.
    """
    out = classify_login_error(asyncssh.ChannelOpenError(code, reason), who="login 'admin'")
    assert out == LoginOutcome(state=state, detail=detail)


def test_a_reasonless_hop_failure_still_states_a_reason():
    """asyncssh's ``reason`` IS its ``str``, so a reason-less error carries no text at all.

    A not-checkable is specified as "no honest check exists; reason stated"
    (spec 2026-09-14 section 3), so the code has to become the reason when the
    hop supplies none -- an empty detail states nothing. What matters besides
    is that it is still read as a hop failure: the catch-all would put
    ``login 'admin': ChannelOpenError:`` in the row and call it login-failed.
    """
    exc = asyncssh.ChannelOpenError(asyncssh.OPEN_UNKNOWN_CHANNEL_TYPE, "")
    assert str(exc) == ""
    out = classify_login_error(exc, who="login 'admin'")
    assert out == LoginOutcome(
        state="not-checkable",
        detail=f"channel open failed (code {asyncssh.OPEN_UNKNOWN_CHANNEL_TYPE})",
    )


def test_a_wrapped_hop_refusal_is_still_closed():
    """The session layer re-raises the forward failure; the chain walk must reach it."""
    wrapped = SessionSetupError("u1: could not open a session")
    wrapped.__cause__ = asyncssh.ChannelOpenError(asyncssh.OPEN_CONNECT_FAILED, "Connect failed")
    out = classify_login_error(wrapped, who="login 'admin'")
    assert out == LoginOutcome(state="closed", detail="connection refused (via hop)")


def test_a_suppressed_context_is_not_read_as_the_failure():
    """``raise X from None`` says the context is irrelevant; the walk must honour it.

    Mutation: walk ``__context__`` unconditionally and an unrelated earlier
    denial captured by the interpreter renames the failure.
    """
    suppressed = ConnectionError("shell never became ready after open -- no prompt")
    suppressed.__context__ = asyncssh.PermissionDenied("Permission denied")
    suppressed.__suppress_context__ = True
    out = classify_login_error(suppressed, who="login 'admin'")
    assert out.state == "login-failed"
    assert out.detail == "login 'admin': shell never became ready after open -- no prompt"


@pytest.mark.asyncio
async def test_a_refused_port_is_closed_and_the_copy_is_closed(monkeypatch):
    """Loopback:1 refuses in milliseconds (the repository's own no-real-transport pattern)."""
    closed = []
    orig_close = UnixHost.close

    async def spy_close(self):
        closed.append(self.ssh_options.port)
        await orig_close(self)

    monkeypatch.setattr(UnixHost, "close", spy_close)
    host = _host()
    out = await attempt_term_login(host, "ssh", 1, login=None, timeout=5.0)
    assert out.state == "closed"
    assert closed == [1]  # the COPY's port, not the original's 22
    assert host.ssh_options.port == 22


@pytest.mark.asyncio
async def test_permission_denied_is_login_failed_naming_the_cred(monkeypatch):
    async def deny(*_a, **_k):
        raise asyncssh.PermissionDenied("Permission denied")

    monkeypatch.setattr("otto.host.connections.ssh_connect", deny)
    out = await attempt_term_login(_host(), "ssh", 2222, login=None, timeout=5.0)
    assert out == LoginOutcome(
        state="login-failed", detail="login 'admin': permission denied", login="admin"
    )


@pytest.mark.asyncio
async def test_the_scoped_ftp_cred_is_named_in_its_identity_form(monkeypatch):
    async def refuse(*_a, **_k):
        raise LoginProxyError("u1: ftp login refused for 'ftpuser' (530)")

    monkeypatch.setattr("otto.host.connections.ConnectionManager.ftp", refuse)
    out = await attempt_ftp_login(_host(), 21, login="ftpuser", timeout=5.0)
    assert out.state == "login-failed"
    assert out.detail.startswith("login 'ftpuser [ftp]' (--user):")


@pytest.mark.asyncio
async def test_a_hung_login_is_timeout_under_the_injected_budget(monkeypatch):
    """Mutation: inherit the family timeout and this test runs for 10 s."""

    async def hang(*_a, **_k):
        await asyncio.sleep(30)

    monkeypatch.setattr("otto.host.connections.ssh_connect", hang)
    out = await attempt_term_login(_host(), "ssh", 2222, login=None, timeout=0.05)
    assert out.state == "timeout"


@pytest.mark.asyncio
async def test_a_user_override_names_the_login_asked_for_and_marks_it(monkeypatch):
    """Mutation: name transport_cred_for's direct end and a proxied --user reads 'admin'."""

    async def deny(*_a, **_k):
        raise asyncssh.PermissionDenied("Permission denied")

    monkeypatch.setattr("otto.host.connections.ssh_connect", deny)
    host = _host(
        creds=[
            Cred(login="admin", password="pw"),
            Cred(login="root", proxy="su", via="admin"),
        ]
    )
    out = await attempt_term_login(host, "ssh", 2222, login="root", timeout=5.0)
    assert out == LoginOutcome(
        state="login-failed", detail="login 'root' (--user): permission denied", login="root"
    )


@pytest.mark.asyncio
async def test_a_term_with_no_applicable_cred_attempts_nothing(monkeypatch):
    """Spec 3.2: no cred applies, so the row is not-checkable and no login is attempted."""
    called = []

    async def boom(*_a, **_k):
        called.append(1)
        raise AssertionError("no login may be attempted")

    monkeypatch.setattr(UnixHost, "run", boom)
    monkeypatch.setattr("otto.host.connections.ssh_connect", boom)
    host = _host(creds=[Cred(login="ftpuser", password="pw2", protocols=["ftp"])])
    out = await attempt_term_login(host, "telnet", 2323, login=None, timeout=5.0)
    assert out == LoginOutcome(state="not-checkable", detail="no cred applies to telnet")
    assert called == []


@pytest.mark.asyncio
async def test_an_ftp_candidate_with_no_applicable_cred_attempts_nothing(monkeypatch):
    called = []

    async def boom(*_a, **_k):
        called.append(1)
        raise AssertionError("no login may be attempted")

    monkeypatch.setattr("otto.host.connections.ConnectionManager.ftp", boom)
    host = _host(creds=[Cred(login="admin", password="pw", protocols=["ssh"])])
    out = await attempt_ftp_login(host, 21, login=None, timeout=5.0)
    assert out == LoginOutcome(state="not-checkable", detail="no cred applies to ftp")
    assert called == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("attempt", "seam"),
    [
        (
            lambda host: attempt_term_login(host, "ssh", 2222, login=None, timeout=10.0),
            "otto.host.connections.ssh_connect",
        ),
        (
            lambda host: attempt_ftp_login(host, 2121, login=None, timeout=10.0),
            "otto.host.connections.ConnectionManager.ftp",
        ),
    ],
    ids=["term", "ftp"],
)
async def test_an_attempt_cancelled_by_the_outer_budget_still_closes_its_copy(
    monkeypatch, attempt, seam
):
    """The survey budget cancels the attempt mid-login; the copy must not be dropped.

    `engine._bounded` grants each attempt `min(timeout, remaining budget)`, so
    a short remaining budget cancels `copy.run` / `copy.connections.ftp()`
    from OUTSIDE. `CancelledError` is not an `Exception`, so the ordinary
    close was skipped and the copy -- with a possibly-established transport to
    the target -- was dropped unreferenced: a half-logged-in session left on
    the device, and an unclosed-transport ResourceWarning that this repository turns
    into a hard error.

    Mutation: delete the `except asyncio.CancelledError` arm and `closed` is
    empty (the reviewer's reproduction read `copies closed: 0`).
    """
    closed: list[int] = []
    orig_close = UnixHost.close

    async def spy_close(self):
        closed.append(self.ssh_options.port)
        await orig_close(self)

    hanging = asyncio.Event()

    async def hang(*_a, **_k):
        hanging.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(UnixHost, "close", spy_close)
    monkeypatch.setattr(seam, hang)
    attempted = asyncio.ensure_future(attempt(_host()))
    await asyncio.wait_for(hanging.wait(), LONG_DEADLINE)
    attempted.cancel()
    with pytest.raises(asyncio.CancelledError):
        await attempted
    assert closed, "the cancelled attempt never closed its copy"


# ---------------------------------------------------------------------------
# asyncssh belongs to the SSH shapes only (spec 2026-09-26 R18)
# ---------------------------------------------------------------------------


def test_classify_login_error_never_imports_asyncssh_for_non_ssh_failures():
    """Every non-SSH failure shape ``_named_failure`` recognises must classify
    without ever loading asyncssh -- a fresh interpreter proves it, since a
    module already in ``sys.modules`` (this test file imports asyncssh itself)
    would hide an eager import back in the product code.
    """
    code = (
        "import sys\n"
        "from otto.host.login_proxy import LoginProxyError\n"
        "from otto.host.survey.login import classify_login_error\n"
        "\n"
        "classify_login_error(ConnectionRefusedError(), who='login x')\n"
        "classify_login_error(LoginProxyError('x'), who='login x')\n"
        "classify_login_error(TimeoutError(), who='login x')\n"
        "classify_login_error(\n"
        "    ConnectionError('shell never became ready'), who='login x'\n"
        ")\n"
        "wrapped = ConnectionError('shell never became ready')\n"
        "wrapped.__cause__ = ConnectionRefusedError()\n"
        "classify_login_error(wrapped, who='login x')\n"
        "print('asyncssh' in sys.modules)\n"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip().splitlines()[-1] == "False", out.stdout + out.stderr


def test_asyncssh_timeout_error_still_classifies_as_timeout():
    """``asyncssh.TimeoutError`` is recognised by :func:`_raised_by_asyncssh`
    (it is asyncssh's own class), but none of ``_named_ssh_failure``'s three
    arms match it, so it MUST fall through to the neutral timeout arm rather
    than being swallowed as "no SSH shape matched, nothing else to try."

    Mutation: skip the fall-through (return ``_named_ssh_failure``'s ``None``
    straight to the caller) and this misclassifies as the generic
    ``login-failed`` catch-all instead of ``timeout``.
    """
    exc = asyncssh.TimeoutError(
        env=None,
        command=None,
        subsystem=None,
        exit_status=None,
        exit_signal=None,
        returncode=None,
        stdout="",
        stderr="",
    )
    out = classify_login_error(exc, who="login 'admin'")
    assert out.state == "timeout"


def test_raised_by_asyncssh_walks_the_mro():
    """Recognises an asyncssh exception, a local subclass of one, and rejects a builtin."""

    class _LocalSubclass(asyncssh.PermissionDenied):
        """A subclass defined outside asyncssh's own modules."""

    assert _raised_by_asyncssh(asyncssh.PermissionDenied("denied"))
    assert _raised_by_asyncssh(_LocalSubclass("denied"))
    assert not _raised_by_asyncssh(ValueError("not ssh"))


@pytest.mark.asyncio
async def test_a_session_that_opened_carries_its_terminal_mapping(monkeypatch):
    """Read off the copy before it closes: the handshake measured it on that session."""

    async def ok(self, *_a, **_k):
        return None

    monkeypatch.setattr(UnixHost, "run", ok)
    monkeypatch.setattr(UnixHost, "terminal_mapping", property(lambda self: "onlcr"))
    out = await attempt_term_login(_host(), "ssh", 2222, login=None, timeout=5.0)
    assert out.state == "supported"
    assert out.terminal_mapping == "onlcr"


@pytest.mark.asyncio
async def test_a_failed_login_claims_no_terminal_mapping(monkeypatch):
    async def deny(*_a, **_k):
        raise asyncssh.PermissionDenied("Permission denied")

    monkeypatch.setattr("otto.host.connections.ssh_connect", deny)
    out = await attempt_term_login(_host(), "ssh", 2222, login=None, timeout=5.0)
    assert out.terminal_mapping is None


@pytest.mark.asyncio
async def test_a_close_after_the_outer_budget_cancelled_the_attempt_is_bounded(monkeypatch):
    """The caught cancellation arms the teardown deadline at entry (held=), so a
    close that never returns is abandoned at it, not held until a further
    cancellation (before: the attempt hung on the close)."""
    from otto.invocation import RunPolicy, install_policy, reset_binding

    entered = asyncio.Event()

    async def close_forever(self):
        entered.set()
        await asyncio.Event().wait()

    async def hang(*_a, **_k):
        await asyncio.Event().wait()

    monkeypatch.setattr(UnixHost, "close", close_forever)
    monkeypatch.setattr("otto.host.connections.ConnectionManager.ftp", hang)
    binding = install_policy(RunPolicy(teardown_deadline=0))
    try:
        task = asyncio.ensure_future(attempt_ftp_login(_host(), 2121, login=None, timeout=60.0))
        await asyncio.sleep(0)
        task.cancel()  # the outer budget, as engine._bounded's wait_for does
        async with running_at(task, entered.wait(), cmd="the attempt"):
            with pytest.raises(asyncio.CancelledError):
                # A bound that only turns a hang into a failure, never a pass.
                await asyncio.wait_for(task, 5)
    finally:
        reset_binding(binding)


def test_a_host_closed_while_it_is_surveyed_says_nothing_about_the_login():
    out = classify_login_error(HopTransportTornDownError("box: closed"), who="login 'admin'")
    assert (out.state, out.detail) == ("not-checkable", "box: closed")
