"""The login bridge runs the session-setup hook before the pumps start."""

import asyncio
import dataclasses
import signal
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pydantic import SecretBytes, SecretStr

from otto.host import interact
from otto.host.command_frame import BashFrame, RawFrame, ZephyrFrame
from otto.host.element import Element
from otto.host.login_proxy import Cred
from otto.host.options import ConsoleOptions
from otto.host.secret_wire import reveal_bytes
from otto.host.session import BridgeSetup
from otto.host.session_setup import SESSION_SETUPS, SessionSetup, register_session_setup
from otto.host.unix_host import UnixHost
from otto.logger.mode import LogMode
from tests._fixtures.dialect_shell import DialectShell
from tests.unit.host.test_interact import _is_resync_probe, _make_fake_asyncssh, _resync_reply


class _Console:
    """write_remote/read_remote closures over a DialectShell.

    ``DialectShell.reply()`` answers only the LAST write, so a read issued
    when the console has nothing to say for that write is a SILENT console,
    not a closed one. It is spelled here as ``asyncio.TimeoutError`` (the
    fixture's own idiom, see ``DialectSession.read_transport_until``) rather
    than as an empty chunk: an empty chunk is EOF, and the product treats
    EOF as the transport dying — which would kill the session under the
    login proxy's credential-prompt watch instead of letting it time out.
    Raising the timeout the read would have hit anyway is behaviourally the
    same for every caller and costs no wall clock.
    """

    def __init__(self, shell: DialectShell, *, trailer: str = "", trailer_after: str = "") -> None:
        self.shell = shell
        self.sent: list[bytes] = []
        # A real console keeps talking after the framed reply — it prints the
        # prompt the human is about to type at. *trailer* appends that to the
        # answer to any write containing *trailer_after*, which is how the
        # residual gets something specific to be.
        self.trailer = trailer
        self.trailer_after = trailer_after

    async def write_remote(self, data: bytes) -> None:
        self.sent.append(data)
        self.shell.wrote(data.decode())

    async def read_remote(self) -> bytes:
        reply = self.shell.reply()
        if reply is None:
            raise asyncio.TimeoutError("the console has nothing to say")
        if self.trailer and self.trailer_after in self.shell.writes[-1]:
            reply += self.trailer
        return reply.encode()


def _bridge_kwargs():
    """Patch _run_bridge and capture its kwargs; return (patch cm, holder)."""
    holder: dict = {}

    async def fake_bridge(**kw):
        holder.update(kw)

    return patch.object(interact, "_run_bridge", new=fake_bridge), holder


def _ssh_process(console: _Console) -> MagicMock:
    """An asyncssh process whose stdin and stdout are *console*'s two ends."""
    proc = MagicMock()

    def write(data: bytes) -> None:
        console.sent.append(data)
        console.shell.wrote(data.decode())

    proc.stdin.write = write
    proc.stdout.read = lambda _n: console.read_remote()
    proc.close = MagicMock()
    proc.returncode = None
    return proc


def _hooked_host(creds: list[Cred], setup_name: str) -> UnixHost:
    """A lab-shaped Unix host carrying a hook and the DEFAULT ``shell_history``."""
    return UnixHost(
        ip="10.0.0.1",
        element=Element(name="box"),
        creds=creds,
        log=LogMode.QUIET,
        session_setup=SessionSetup(name=setup_name),
    )


async def _login_over_a_console(host: UnixHost, console: _Console, *, login_target: str):
    """Drive ``UnixHost.run_login``'s ssh arm against *console*; return every write.

    The bridge is entered through the HOST, not through
    ``_run_session_setup_on_bridge`` directly, because the host's own
    ``shell_history`` field is the subject: a test that called the bridge
    helper could only make a claim about a parameter, and the absence of that
    parameter is the whole point.
    """
    conn = MagicMock()
    conn.create_process = AsyncMock(return_value=_ssh_process(console))

    async def ssh():
        return conn

    host._connections = SimpleNamespace(
        credentials=("admin", SecretStr("pw")), login_target=login_target, ssh=ssh
    )
    fake_asyncssh = _make_fake_asyncssh()
    with (
        patch.dict(sys.modules, {"asyncssh": fake_asyncssh}),
        patch.object(interact, "_run_bridge", new=AsyncMock()),
        patch.object(interact, "_setup_raw_mode", return_value=None),
        patch.object(interact, "_restore_terminal"),
        patch.object(interact.sys, "stdin"),
    ):
        interact.sys.stdin.isatty = lambda: False
        interact.sys.stdin.fileno = lambda: 0
        await host.run_login()
    return [w.decode() for w in console.sent]


@pytest.fixture
def hook():
    calls = []

    async def fn(session, ctx):
        calls.append(ctx.kind)
        await session.run("export APP_ENV=lab")

    register_session_setup("t7-export", fn, overwrite=True)
    yield calls
    SESSION_SETUPS.unregister(name="t7-export")


@pytest.mark.asyncio
async def test_bridge_sequence_for_a_hook_host(hook):
    console = _Console(DialectShell())
    await interact._run_session_setup_on_bridge(
        write_remote=console.write_remote,
        read_remote=console.read_remote,
        newline=b"\n",
        host_name="h",
        host_id="h",
        bridge=BridgeSetup(
            setup=SessionSetup(name="t7-export"),
            landing_frame=None,
            target_frame=BashFrame(),
            creds=[Cred(login="admin", password="pw")],
            init_timeout=None,
        ),
        proxy_hops=[],
        via_login="admin",
        log_line=lambda _l: None,
    )
    writes = [w.decode() for w in console.sent]
    # -1 defaults on purpose: a step that never happened has to surface as a
    # failed comparison naming it, not as a StopIteration from the generator.
    i_ready1 = next((i for i, w in enumerate(writes) if "READY__" in w), -1)
    i_restore_landing = next((i for i, w in enumerate(writes) if "stty echo" in w), -1)
    i_hook = next((i for i, w in enumerate(writes) if "export APP_ENV" in w), -1)
    i_ready2 = next((i for i, w in enumerate(writes) if "READY__" in w and i > i_hook), -1)
    i_restore_target = next(
        (i for i, w in enumerate(writes) if "stty echo" in w and i > i_ready2), -1
    )
    assert i_ready1 < i_restore_landing
    assert i_restore_landing < i_hook
    assert i_hook < i_ready2
    assert i_ready2 < i_restore_target
    assert hook == ["bridge"]


@pytest.mark.asyncio
async def test_bridge_replays_hops_over_the_framed_session_before_the_hook(hook, capsys):
    console = _Console(DialectShell())
    hop = Cred(login="mysql", proxy="su", via="admin")
    await interact._run_session_setup_on_bridge(
        write_remote=console.write_remote,
        read_remote=console.read_remote,
        newline=b"\n",
        host_name="h",
        host_id="h",
        bridge=BridgeSetup(
            setup=SessionSetup(name="t7-export"),
            landing_frame=None,
            target_frame=BashFrame(),
            creds=[Cred(login="admin", password="pw"), hop],
            init_timeout=None,
        ),
        proxy_hops=[hop],
        via_login="admin",
        log_line=lambda _l: None,
    )
    writes = [w.decode() for w in console.sent]
    i_hook = next((i for i, w in enumerate(writes) if "export APP_ENV" in w), -1)
    assert writes.index("su - mysql\n") < i_hook
    # The hook path announces the hops the same way _replay_proxy_hops does —
    # the human is watching a terminal that goes quiet while su runs.
    assert "[otto] proxying to mysql..." in capsys.readouterr().err


@pytest.mark.asyncio
@pytest.mark.parametrize("last_line", [None, "2>/dev/null stty echo || :", "shell echo on"])
async def test_a_last_line_is_typed_once_and_bare(hook, last_line):
    """The frame's own restore line, given as the last line, is not framed and not typed early.

    A landing whose restore line is another one still gets its own first.
    """
    console = _Console(DialectShell())
    residual = await interact._run_session_setup_on_bridge(
        write_remote=console.write_remote,
        read_remote=console.read_remote,
        newline=b"\n",
        host_name="h",
        host_id="h",
        bridge=BridgeSetup(
            setup=SessionSetup(name="t7-export"),
            landing_frame=None,
            target_frame=BashFrame(),
            creds=[],
            init_timeout=None,
        ),
        proxy_hops=[],
        via_login="",
        log_line=lambda _l: None,
        last_line=last_line,
    )
    assert isinstance(residual, bytes)
    restore = BashFrame().restore_interactive()
    restores = [w.decode() for w in console.sent if restore.encode() in w]
    assert len(restores) == (1 if last_line == restore else 2)
    assert (restores[-1] == f"{restore}\n") is (last_line is not None)


@pytest.mark.asyncio
async def test_raw_landing_on_the_bridge_sends_nothing_before_the_hook():
    async def fn(session, ctx):
        await session.send("python3\n")

    register_session_setup("t7-raw", fn, overwrite=True)
    try:
        console = _Console(DialectShell())
        await interact._run_session_setup_on_bridge(
            write_remote=console.write_remote,
            read_remote=console.read_remote,
            newline=b"\n",
            host_name="h",
            host_id="h",
            bridge=BridgeSetup(
                setup=SessionSetup(name="t7-raw"),
                landing_frame=RawFrame(),
                target_frame=ZephyrFrame(),
                creds=[],
                init_timeout=None,
            ),
            proxy_hops=[],
            via_login="",
            log_line=lambda _l: None,
        )
        assert console.sent[0] == b"python3\n"
    finally:
        SESSION_SETUPS.unregister(name="t7-raw")


@pytest.mark.asyncio
async def test_telnet_bridge_translates_every_newline_of_a_multiline_payload():
    sent: list[bytes] = []

    async def write_remote(data: bytes) -> None:

        data = reveal_bytes(data)  # what the transport writes
        sent.append(data)

    async def read_remote() -> bytes:
        return b""

    s = interact._BridgeShellSession(
        write_remote, read_remote, newline=b"\r", command_frame=BashFrame()
    )
    await s.write_transport(data="a\nb\r\nc\n")
    assert sent == [b"a\rb\rc\r"]


@pytest.mark.asyncio
async def test_run_ssh_login_without_a_hook_takes_todays_path(hook):
    """No session_setup -> _replay_proxy_hops runs and no bridge session is built."""
    proc = MagicMock()
    proc.stdin.write = MagicMock()
    proc.stdout.read = AsyncMock(return_value=b"")
    proc.close = MagicMock()
    proc.returncode = None
    conn = MagicMock()
    conn.create_process = AsyncMock(return_value=proc)
    residual = b"\nroot@lab:~# "
    bridge_cm, bridge_kw = _bridge_kwargs()
    with (
        patch.dict(sys.modules, {"asyncssh": _make_fake_asyncssh()}),
        bridge_cm,
        patch.object(
            interact, "_replay_proxy_hops", new=AsyncMock(return_value=residual)
        ) as replay,
        patch.object(interact, "_run_session_setup_on_bridge", new=AsyncMock()) as setup,
        patch.object(interact, "_setup_raw_mode", return_value=None),
        patch.object(interact, "_restore_terminal"),
        patch.object(interact.sys, "stdin"),
    ):
        interact.sys.stdin.isatty = lambda: False
        interact.sys.stdin.fileno = lambda: 0
        await interact.run_ssh_login(conn=conn, host_name="h")
    replay.assert_awaited_once()
    setup.assert_not_awaited()
    # What the hops read past their last match reaches the human, as a hook's does.
    assert bridge_kw["prelude"] == residual


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("returncode", "late_returncode", "remote_ended", "expected", "bound"),
    [
        (0, None, True, 0, None),
        (1, None, True, 1, None),
        (None, None, True, None, 5.0),
        # asyncssh answers the negative signal number for a signal death, and
        # -99 for a signal name this Python does not know: no number to report.
        (-int(signal.SIGINT), None, True, 130, None),
        (-int(signal.SIGTERM), None, True, 143, None),
        (-99, None, True, None, None),
        # The status arrives only after the channel closes: a remote that
        # ended waits for the close, generously, and returns it.
        (None, 1, True, 1, 5.0),
        # The user ended the bridge: no status is coming, so the wait is short.
        (None, None, False, None, 0.2),
        (None, 1, False, 1, 0.2),
    ],
    ids=[
        "zero",
        "one",
        "none",
        "sigint",
        "sigterm",
        "unknown-signal",
        "status-after-close",
        "user-ended-none",
        "user-ended-late-status",
    ],
)
async def test_run_ssh_login_returns_the_remote_exit_status(
    hook, returncode, late_returncode, remote_ended, expected, bound
):
    """The bridge ended; what the remote process said is the caller's to use."""
    proc = MagicMock()
    proc.stdin.write = MagicMock()
    proc.stdout.read = AsyncMock(return_value=b"")
    proc.close = MagicMock()
    proc.returncode = returncode

    async def _wait_closed():
        if late_returncode is not None:
            proc.returncode = late_returncode

    proc.wait_closed = AsyncMock(side_effect=_wait_closed)
    conn = MagicMock()
    conn.create_process = AsyncMock(return_value=proc)
    bounds: list[float] = []
    real_wait_for = asyncio.wait_for

    async def _spy_wait_for(aw, timeout=None):
        bounds.append(timeout)
        return await real_wait_for(aw, timeout=timeout)

    with (
        patch.dict(sys.modules, {"asyncssh": _make_fake_asyncssh()}),
        patch.object(interact, "_run_bridge", new=AsyncMock(return_value=remote_ended)),
        patch.object(interact, "_replay_proxy_hops", new=AsyncMock()),
        patch.object(interact, "_setup_raw_mode", return_value=None),
        patch.object(interact, "_restore_terminal"),
        patch.object(interact.sys, "stdin"),
        patch.object(interact.asyncio, "wait_for", new=_spy_wait_for),
    ):
        interact.sys.stdin.isatty = lambda: False
        interact.sys.stdin.fileno = lambda: 0
        assert await interact.run_ssh_login(conn=conn, host_name="h") == expected
    # Only an absent status is waited for; a present one is read as is.
    assert proc.wait_closed.await_count == (1 if bound is not None else 0)
    assert bounds == ([] if bound is None else [bound])
    proc.close.assert_called_once()


@pytest.mark.asyncio
async def test_run_ssh_login_with_a_hook_uses_the_bridge_session(hook):
    proc = MagicMock()
    proc.stdin.write = MagicMock()
    proc.stdout.read = AsyncMock(return_value=b"")
    proc.close = MagicMock()
    proc.returncode = None
    conn = MagicMock()
    conn.create_process = AsyncMock(return_value=proc)
    residual = b"admin@lab:~$ "
    bridge_cm, bridge_kw = _bridge_kwargs()
    with (
        patch.dict(sys.modules, {"asyncssh": _make_fake_asyncssh()}),
        bridge_cm,
        patch.object(interact, "_replay_proxy_hops", new=AsyncMock()) as replay,
        patch.object(
            interact, "_run_session_setup_on_bridge", new=AsyncMock(return_value=residual)
        ) as setup,
        patch.object(interact, "_setup_raw_mode", return_value=None),
        patch.object(interact, "_restore_terminal"),
        patch.object(interact.sys, "stdin"),
    ):
        interact.sys.stdin.isatty = lambda: False
        interact.sys.stdin.fileno = lambda: 0
        await interact.run_ssh_login(
            conn=conn,
            host_name="h",
            bridge_setup=BridgeSetup(
                setup=SessionSetup(name="t7-export"),
                landing_frame=None,
                target_frame=BashFrame(),
                creds=[],
                init_timeout=None,
            ),
        )
    replay.assert_not_awaited()
    setup.assert_awaited_once()
    # The residual is not merely produced: it reaches the bridge as the prelude,
    # which is the only way the human ever sees the prompt they are sitting at.
    assert bridge_kw["prelude"] == residual


@pytest.mark.asyncio
async def test_the_prelude_reaches_both_the_terminal_and_the_session_log():
    """Residual bytes the pumps never saw are still shown and still logged."""
    lines: list[str] = []

    async def write_remote(data: bytes) -> None:
        return None

    async def read_remote() -> bytes:
        return b""

    with (
        patch.object(interact, "_setup_raw_mode", return_value=None),
        patch.object(interact, "_restore_terminal"),
        patch.object(interact.sys, "stdin"),
        patch.object(interact.os, "write") as os_write,
    ):
        interact.sys.stdin.isatty = lambda: False
        interact.sys.stdin.fileno = lambda: 0
        await interact._run_bridge(
            write_remote=write_remote,
            read_remote=read_remote,
            install_sigwinch=lambda: lambda: None,
            on_output_line=lines.append,
            prelude=b"admin@lab:~$ ",
        )
    assert lines == ["admin@lab:~$ "]
    assert os_write.call_args_list[0].args == (1, b"admin@lab:~$ ")


@pytest.mark.asyncio
async def test_the_hook_sees_the_identity_the_hops_left_the_bridge_in():
    """current_user is seeded and stamped, so as_user() does not re-hop to via."""
    seen: list[str] = []

    async def fn(session, ctx):
        seen.append(session.current_user)

    register_session_setup("t7-identity", fn, overwrite=True)
    try:
        console = _Console(DialectShell())
        hop = Cred(login="mysql", proxy="su", via="admin")
        await interact._run_session_setup_on_bridge(
            write_remote=console.write_remote,
            read_remote=console.read_remote,
            newline=b"\n",
            host_name="h",
            host_id="h",
            bridge=BridgeSetup(
                setup=SessionSetup(name="t7-identity"),
                landing_frame=None,
                target_frame=BashFrame(),
                creds=[Cred(login="admin", password="pw"), hop],
                init_timeout=None,
            ),
            proxy_hops=[hop],
            via_login="admin",
            log_line=lambda _l: None,
        )
        assert seen == ["mysql"]
    finally:
        SESSION_SETUPS.unregister(name="t7-identity")


@pytest.mark.asyncio
async def test_the_bridge_never_quiets_history_whatever_the_host_field_says(hook):
    """``otto login`` hands a human a shell whose up-arrow recall still works.

    The host here carries the DEFAULT ``shell_history`` (suppression on), a
    login-proxy hop and a hook, so every stage that could carry the payload
    runs: the landing handshake, the hop's resync probe, the hook's own framed
    command and the target handshake. None of them may carry a byte of it —
    ``set +o history`` would cost the human the recall of everything they type
    afterwards, which is the trade the shell-history docs refuse to make for
    ``login``.
    """
    console = _Console(DialectShell())
    hop = Cred(login="mysql", proxy="su", via="admin")
    host = _hooked_host([Cred(login="admin", password="pw"), hop], "t7-export")
    assert host.shell_history is False  # the default, and the field under test
    writes = await _login_over_a_console(host, console, login_target="mysql")

    readies = [w for w in writes if "READY__" in w]
    assert len(readies) == 2, writes  # landing handshake + frame entry
    assert "su - mysql\n" in writes
    probes = [w for w in writes if "$(id -un)" in w]
    assert probes, writes
    assert any("export APP_ENV" in w for w in writes), writes

    stream = "".join(writes)
    assert "HISTFILE" not in stream
    assert "set +o history" not in stream


@pytest.mark.asyncio
async def test_the_default_bridge_leaves_shell_history_alone(hook):
    console = _Console(DialectShell())
    await interact._run_session_setup_on_bridge(
        write_remote=console.write_remote,
        read_remote=console.read_remote,
        newline=b"\n",
        host_name="h",
        host_id="h",
        bridge=BridgeSetup(
            setup=SessionSetup(name="t7-export"),
            landing_frame=None,
            target_frame=BashFrame(),
            creds=[],
            init_timeout=None,
        ),
        proxy_hops=[],
        via_login="admin",
        log_line=lambda _l: None,
    )
    assert BashFrame().quiet_history() not in console.sent[0].decode()
    # The person keeps their shell's `!` recall and `#` reading (#1346).
    assert all(BashFrame().script_parsing() not in line.decode() for line in console.sent)
    # ...and TAB completion: no editor is told TAB is a character (#1356).
    statements = [st for st in BashFrame().script_parsing().split("; ") if "bind" in st]
    assert len(statements) == 3, statements
    assert all(st not in line.decode() for st in statements for line in console.sent)


@pytest.mark.asyncio
async def test_the_residual_is_what_the_console_said_after_the_last_framed_match(hook):
    """The bytes past the final END sentinel are returned, not dropped."""
    console = _Console(DialectShell(), trailer="admin@lab:~$ ", trailer_after="stty echo")
    residual = await interact._run_session_setup_on_bridge(
        write_remote=console.write_remote,
        read_remote=console.read_remote,
        newline=b"\n",
        host_name="h",
        host_id="h",
        bridge=BridgeSetup(
            setup=SessionSetup(name="t7-export"),
            landing_frame=None,
            target_frame=BashFrame(),
            creds=[],
            init_timeout=None,
        ),
        proxy_hops=[],
        via_login="admin",
        log_line=lambda _l: None,
    )
    # The newline is the one that terminated the END sentinel's line — the human
    # is on a fresh line at the prompt, which is exactly what they should see.
    assert residual == b"\nadmin@lab:~$ "


# What the remote printed after the last automation match, in the same read:
# the prompt the human lands at, whose ``\xc3\xa9`` is split -- only its first
# byte has arrived, so the reader's decoder holds it, not its text.
_SPLIT_PROMPT = b"root@caf\xc3"


async def _residual_after_the_hook(tail: bytes) -> bytes:
    """The hook path's handoff, with *tail* following its last framed match."""
    console = _Console(DialectShell())

    async def read_remote() -> bytes:
        # Every terminal restore is answered with *tail*, as the trailer test
        # does; only the last one's is past the final match.
        chunk = await console.read_remote()
        return chunk + tail if "stty echo" in console.shell.writes[-1] else chunk

    return await interact._run_session_setup_on_bridge(
        write_remote=console.write_remote,
        read_remote=read_remote,
        newline=b"\n",
        host_name="h",
        host_id="h",
        bridge=BridgeSetup(
            setup=SessionSetup(name="t7-export"),
            landing_frame=None,
            target_frame=BashFrame(),
            creds=[],
            init_timeout=None,
        ),
        proxy_hops=[],
        via_login="admin",
        log_line=lambda _l: None,
    )


async def _residual_after_the_hops(tail: bytes) -> bytes:
    """The no-hook path's handoff, with *tail* following its last hop's resync match."""
    sent: list[bytes] = []
    pending = [tail]

    async def write_remote(data: bytes) -> None:
        sent.append(reveal_bytes(data))

    async def read_remote() -> bytes:
        if sent and _is_resync_probe(sent[-1]):
            # The tail follows the hop's resync, not the landing proof before it.
            switched = any(w.startswith(b"su ") for w in sent)
            return _resync_reply(sent) + (pending.pop() if pending and switched else b"")
        return b"Password:"

    return await interact._replay_proxy_hops(
        write_remote=write_remote,
        read_remote=read_remote,
        newline=b"\n",
        proxy_hops=[Cred(login="mysql", password="pw", proxy="su", via="admin")],
        via_login="admin",
        host_id="h",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("handoff", [_residual_after_the_hook, _residual_after_the_hops])
async def test_the_residual_keeps_what_the_last_read_had_past_the_match(hook, handoff):
    """Both bridge handoffs return everything read past the final automation
    match, a split character's held first byte included, so the raw pump's next
    bytes complete it on the human's terminal. The leading newline is the one
    that ended the matched line."""
    assert await handoff(_SPLIT_PROMPT) == b"\n" + _SPLIT_PROMPT


@pytest.mark.asyncio
async def test_a_hooks_own_switch_user_is_not_quieted_on_the_bridge():
    """The handle carries no prefix, so an su the HOOK performs is unquieted too.

    The same promise one layer in: the hook's session handle is built with an
    empty history prefix, so a ``switch_user`` the hook performs leaves the
    elevated shell's history alone as well.
    """

    async def fn(session, ctx):
        await session.switch_user(user="mysql")

    register_session_setup("t7-switch", fn, overwrite=True)
    try:
        console = _Console(DialectShell())
        host = _hooked_host(
            [Cred(login="admin", password="pw"), Cred(login="mysql", proxy="su", via="admin")],
            "t7-switch",
        )
        assert host.shell_history is False
        writes = await _login_over_a_console(host, console, login_target="admin")
        probes = [w for w in writes if "$(id -un)" in w]
        assert probes, writes
        assert not any("HISTFILE" in p for p in probes), probes
    finally:
        SESSION_SETUPS.unregister(name="t7-switch")


@pytest.mark.asyncio
async def test_the_bridge_handshake_waits_the_host_init_timeout(hook):
    """`otto login` on a hooked host gives its landing shell the host's own deadline (#732)."""
    console = _Console(DialectShell())
    host = dataclasses.replace(
        _hooked_host([Cred(login="admin", password="pw")], "t7-export"), init_timeout=33.0
    )
    built = []
    real = interact._BridgeShellSession

    def spy(*args, **kwargs):
        session = real(*args, **kwargs)
        built.append(session)
        return session

    with patch.object(interact, "_BridgeShellSession", side_effect=spy):
        await _login_over_a_console(host, console, login_target="admin")
    assert [s._init_timeout for s in built] == [33.0]


# ---------------------------------------------------------------------------
# console_login() on the interactive bridge (`otto host <id> login`)
# ---------------------------------------------------------------------------


class _FakeConsoleClient:
    """Records ``login_sequence`` calls; the bridge must delegate to it."""

    owes_logout = False

    def __init__(self) -> None:
        self.login_calls = 0

    async def login_sequence(self) -> None:
        self.login_calls += 1


@pytest.fixture
def console_login_hook():
    """A raw-landing boot-menu hook: it calls console_login() and nothing else."""
    seen: list[str] = []

    async def fn(session, ctx):
        seen.append("hook")
        await session.console_login()

    register_session_setup("t10-console-login", fn, overwrite=True)
    yield seen
    SESSION_SETUPS.unregister(name="t10-console-login")


def _console_bridge_kwargs(console: _Console, **extra):
    return dict(
        write_remote=console.write_remote,
        read_remote=console.read_remote,
        # DialectShell speaks "\n"; the newline is not what these tests are about.
        newline=b"\n",
        host_name="test2",
        host_id="test2",
        bridge=BridgeSetup(
            setup=SessionSetup(name="t10-console-login"),
            landing_frame=RawFrame(),
            target_frame=BashFrame(),
            creds=[Cred(login="test", password="Password1")],
            init_timeout=None,
        ),
        proxy_hops=[],
        via_login="test",
        log_line=lambda _l: None,
        **extra,
    )


@pytest.mark.asyncio
async def test_a_hook_on_the_console_bridge_can_run_the_console_login(console_login_hook):
    """``otto host <id> login`` on a raw-landing console: the hook's
    console_login() reaches the interactive client's login_sequence()."""
    client = _FakeConsoleClient()
    console = _Console(DialectShell())
    await interact._run_session_setup_on_bridge(
        **_console_bridge_kwargs(console, term="console", console_client=client)
    )
    assert console_login_hook == ["hook"]
    assert client.login_calls == 1


@pytest.mark.asyncio
async def test_a_hook_on_a_telnet_bridge_is_refused_console_login_naming_the_term(
    console_login_hook,
):
    """No console client on the bridge: refused, and the refusal names the
    real term rather than ``(term is None)``."""
    from otto.host.session_setup import SessionSetupError

    console = _Console(DialectShell())
    with pytest.raises(
        SessionSetupError, match=r"console_login\(\) needs a console term \(term is 'telnet'\)"
    ):
        await interact._run_session_setup_on_bridge(
            **_console_bridge_kwargs(console, term="telnet")
        )


@pytest.mark.asyncio
async def test_the_bridge_starts_no_work_shell():
    """On a console whose shell outlives the session the bridge still types into the person's shell.

    Its shell is the person's own, so the bridge types no start line and its
    one handshake carries the save and no shell prefix, as before.
    """
    from otto.host.command_frame import handshake_prefix
    from otto.host.session import _WorkShell
    from tests.unit.host._pty_session import outliving_console

    console = _Console(DialectShell())
    s = interact._BridgeShellSession(
        console.write_remote,
        console.read_remote,
        newline=b"\n",
        command_frame=BashFrame(),
        console_client=outliving_console(),
    )
    assert s.shell_outlives_session
    await s._ensure_initialized()

    m = s.markers
    frame = BashFrame()
    prefix = handshake_prefix(frame, m, shell_history=True, save_terminal=True, script_lines=False)
    assert [w.decode() for w in console.sent] == [frame.handshake(m, prefix=prefix)]
    assert s._work_shell is _WorkShell.NOT_USED


@pytest.mark.asyncio
async def test_bridge_session_console_login_without_a_client_is_refused():
    from otto.host.errors import ConsoleError

    async def write_remote(data: bytes) -> None:
        return None

    async def read_remote() -> bytes:
        return b""

    s = interact._BridgeShellSession(
        write_remote, read_remote, newline=b"\r", command_frame=BashFrame()
    )
    assert s.console_client is None
    with pytest.raises(ConsoleError, match="needs a console term"):
        await s.console_login()


def _telnet_client() -> MagicMock:
    client = MagicMock()
    client.reader = AsyncMock()
    client.writer = MagicMock()
    return client


async def _run_telnet_login_with_hook(**kw):
    """Run ``run_telnet_login`` with a hook, capturing the bridge-setup kwargs."""
    with (
        patch.object(interact, "_run_bridge", new=AsyncMock()) as pumps,
        patch.object(
            interact, "_run_session_setup_on_bridge", new=AsyncMock(return_value=b"")
        ) as setup,
        patch.object(interact, "_setup_raw_mode", return_value=None),
        patch.object(interact, "_restore_terminal"),
        patch.object(interact.sys, "stdin"),
    ):
        interact.sys.stdin.isatty = lambda: False
        interact.sys.stdin.fileno = lambda: 0
        await interact.run_telnet_login(
            host_name="h",
            bridge_setup=BridgeSetup(
                setup=SessionSetup(name="t7-export"),
                landing_frame=None,
                target_frame=BashFrame(),
                creds=[],
                init_timeout=None,
            ),
            **kw,
        )
    return {**setup.await_args.kwargs, "persons_write": pumps.await_args.kwargs["write_remote"]}


@pytest.mark.asyncio
async def test_run_telnet_login_hands_a_console_client_to_the_hook_bridge(hook):
    client = _telnet_client()
    kw = await _run_telnet_login_with_hook(client=client, transport_label="console")
    assert kw["term"] == "console"
    assert kw["console_client"] is client


@pytest.mark.asyncio
async def test_run_telnet_login_gives_a_telnet_hook_bridge_no_console_client(hook):
    kw = await _run_telnet_login_with_hook(client=_telnet_client())
    assert kw["term"] == "telnet"
    assert kw["console_client"] is None


@pytest.mark.asyncio
async def test_run_ssh_login_names_the_ssh_term_to_the_hook_bridge(hook):
    proc = MagicMock()
    proc.stdin.write = MagicMock()
    proc.stdout.read = AsyncMock(return_value=b"")
    proc.close = MagicMock()
    proc.returncode = None
    conn = MagicMock()
    conn.create_process = AsyncMock(return_value=proc)
    with (
        patch.dict(sys.modules, {"asyncssh": _make_fake_asyncssh()}),
        patch.object(interact, "_run_bridge", new=AsyncMock()),
        patch.object(
            interact, "_run_session_setup_on_bridge", new=AsyncMock(return_value=b"")
        ) as setup,
        patch.object(interact, "_setup_raw_mode", return_value=None),
        patch.object(interact, "_restore_terminal"),
        patch.object(interact.sys, "stdin"),
    ):
        interact.sys.stdin.isatty = lambda: False
        interact.sys.stdin.fileno = lambda: 0
        await interact.run_ssh_login(
            conn=conn,
            host_name="h",
            bridge_setup=BridgeSetup(
                setup=SessionSetup(name="t7-export"),
                landing_frame=None,
                target_frame=BashFrame(),
                creds=[],
                init_timeout=None,
            ),
        )
    kw = setup.await_args.kwargs
    assert kw["term"] == "ssh"
    assert kw.get("console_client") is None


@pytest.mark.asyncio
async def test_a_hook_types_at_the_pace_the_term_s_options_set_and_a_person_does_not(
    hook, monkeypatch
):
    """One pace for otto's own typing, on the login bridge as on a session."""
    client = _telnet_client()
    client.options = ConsoleOptions(server="s", port=1, write_chunk_size=4, write_chunk_delay=0.015)
    kw = await _run_telnet_login_with_hook(client=client, transport_label="console")
    events: list[bytes | float] = []
    client.writer.write.side_effect = events.append
    real_sleep = asyncio.sleep

    async def sleep(delay: float) -> None:
        events.append(delay)
        await real_sleep(0)

    monkeypatch.setattr(asyncio, "sleep", sleep)
    await kw["write_remote"](b"0123456789")
    assert events == [b"0123", 0.015, b"4567", 0.015, b"89", 0.015]
    events.clear()
    await kw["write_remote"](SecretBytes(b"a-long-password\r"))
    await kw["persons_write"](b"0123456789")
    assert events == [b"a-long-password\r", b"0123456789"]


@pytest.mark.asyncio
async def test_a_login_without_a_hook_replays_its_hops_at_the_same_pace():
    client = _telnet_client()
    client.options = ConsoleOptions(server="s", port=1, write_chunk_size=4)
    with (
        patch.object(interact, "_run_bridge", new=AsyncMock()),
        patch.object(interact, "_replay_proxy_hops", new=AsyncMock(return_value=b"")) as hops,
        patch.object(interact, "_setup_raw_mode", return_value=None),
        patch.object(interact, "_restore_terminal"),
        patch.object(interact.sys, "stdin"),
    ):
        interact.sys.stdin.isatty = lambda: False
        interact.sys.stdin.fileno = lambda: 0
        await interact.run_telnet_login(host_name="h", client=client)
    await hops.await_args.kwargs["write_remote"](b"0123456789")
    assert [c.args[0] for c in client.writer.write.call_args_list] == [b"0123", b"4567", b"89"]
