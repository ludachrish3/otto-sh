"""Faults a transport meets mid-command, and the judges that compare what each route gave.

The scripted sessions drive a real ``SshSession``, ``LocalSession`` or
``TelnetSession`` over a stdout that fails as a script says. :class:`Outcome`
is what one route gave, field by field, with the command line's exit code
taken from the real rendering (:func:`cli_exit_of`), so two routes are
compared on what the product decided, never on a restatement of it.
"""

import asyncio
import dataclasses
import errno
from typing import Any, ClassVar
from unittest.mock import AsyncMock, MagicMock

import pytest
import typer

from otto.host._asyncssh import asyncssh
from otto.host.session import (
    ExecOutput,
    LocalSession,
    ShellSession,
    SshSession,
    timed_out_result,
)
from otto.result import CommandResult
from otto.utils import Status, cli_exposed
from tests.unit.host._session_feed import identity_handshake_reply

HANG = object()  # a read that never answers: the command runs past its budget


def scripted_stdout(ready: str, *script: "bytes | Exception | object") -> AsyncMock:
    """A ``stdout.read`` that answers the handshake, then each *script* step in turn.

    A step is bytes to return, an exception to raise, or ``HANG`` to wait
    until the command's timeout cancels it.
    """
    steps: list[object] = [identity_handshake_reply(ready).encode(), *script]

    async def read(n: int) -> bytes:
        step = steps.pop(0)
        if step is HANG:
            await asyncio.get_running_loop().create_future()
        if isinstance(step, Exception):
            raise step
        assert isinstance(step, bytes)
        return step

    return AsyncMock(side_effect=read)


def ssh_session(*script: "bytes | Exception | object") -> ShellSession:
    conn = MagicMock()
    proc = MagicMock()
    conn.create_process = AsyncMock(return_value=proc)
    s = SshSession(conn)
    proc.stdout.read = scripted_stdout(s._ready_marker, *script)
    return s


def local_session(*script: "bytes | Exception | object") -> ShellSession:
    """A real ``LocalSession`` over a scripted stdout, with no bash started."""
    s = LocalSession()

    async def open_transport() -> None:
        s._process = MagicMock()
        s._process.stdin.drain = AsyncMock()
        stdout = MagicMock()
        stdout.read = scripted_stdout(s._ready_marker, *script)
        s._bind_stdout(stdout)

    s.open_transport = open_transport  # type: ignore[method-assign]
    return s


def telnet_session(*script: "bytes | Exception | object") -> ShellSession:
    """A real ``TelnetSession`` on a real ``TelnetReader`` that fails as a script says.

    The shell answers the handshake; a ``HANG`` step leaves the stream quiet
    and an exception step fails the reader (what telnetlib3 does when the
    socket resets) at the next thing the session writes.
    """
    from telnetlib3.stream_reader import TelnetReader

    from otto.host.session import TelnetSession
    from tests.unit.host._session_feed import onlcr_handshake_reply, writes_handshake
    from tests.unit.host._telnet_fakes import stream_client

    reader = TelnetReader()
    steps = list(script)

    class _Shell:
        session: TelnetSession

        def write(self, data: bytes) -> None:
            text = data.decode(errors="replace").replace("\r", "\n")
            if writes_handshake(text, self.session.markers.ready):
                reader.feed_data(onlcr_handshake_reply(self.session.markers.ready).encode())
                return
            # Later writes (the recovery's probe) follow the failure and
            # have nothing left to script.
            step = steps.pop(0) if steps else None
            if isinstance(step, Exception):
                reader.set_exception(step)

        def is_closing(self) -> bool:
            return False

        def close(self) -> None:
            pass

    shell = _Shell()
    s = TelnetSession(reader=reader, writer=shell, client=stream_client(reader, shell))
    shell.session = s
    return s


TRANSPORTS = [
    pytest.param(ssh_session, id="ssh"),
    pytest.param(local_session, id="local"),
    pytest.param(telnet_session, id="telnet"),
]
DROPS = [
    pytest.param(asyncio.IncompleteReadError(b"", None), "EOF", id="eof"),
    pytest.param(BrokenPipeError("broken pipe"), "broken pipe", id="broken-pipe"),
    pytest.param(ConnectionResetError("reset by peer"), "connection reset", id="reset"),
    pytest.param(ConnectionAbortedError("aborted"), "connection lost", id="aborted"),
]

SSH_LOST = pytest.param(asyncssh.ConnectionLost("gone"), "connection lost", id="ssh-lost")
"""asyncssh's own lost connection, which only an ssh session names a drop."""

RAISED_DROPS = [
    pytest.param(TimeoutError(errno.ETIMEDOUT, "timed out"), id="timed-out"),
    pytest.param(OSError(errno.EHOSTUNREACH, "no route to host"), id="unreachable"),
    pytest.param(asyncssh.DisconnectError(11, "by app"), id="ssh-disconnect"),
]
"""Drops a session does not name lost, so they leave ``run_cmd`` raised."""


@dataclasses.dataclass(frozen=True)
class Outcome:
    """What one route gave for one call, field by field."""

    raised: "type[BaseException] | None"
    """The raised exception's class itself, or ``None`` for a returned result."""
    status: "str | None"
    retcode: "int | None"
    timed_out: "bool | None"
    lost: bool
    """The output is the lost connection's text (``Session died unexpectedly (...)``)."""
    cli_exit: "int | None"
    """What ``otto host <id> <verb>`` exits with for this answer, by the real rendering
    (``None``: the verb leaves the exception raised)."""
    errno: "int | None" = None
    """The raised exception's ``errno``, where it has one."""


def _lost_text() -> str:
    """The lost result's text up to its reason, read off the product's own result."""
    text = ShellSession._lost_result(object.__new__(LocalSession), "", EOFError()).output
    return text[: text.index("(") + 1]


LOST_TEXT = _lost_text()


def _host_verb(got: "CommandResult | BaseException") -> Any:
    """``otto host <id> exec`` over a host whose ``exec`` gives *got*: the real rendering."""
    from otto.cli.expose import make_method_command

    class _Host:
        id = "otto-cf-host"

        @cli_exposed
        async def exec(self, cmd: str) -> CommandResult:
            if isinstance(got, BaseException):
                raise got
            return got

        async def close(self) -> None:
            pass

    @cli_exposed
    async def sample(self, cmd: str) -> CommandResult: ...  # the verb's signature

    class _Ctx:
        obj = _Host()
        meta: ClassVar[dict] = {}

    return make_method_command("exec", sample), _Ctx()


async def cli_exit_of(got: "CommandResult | BaseException") -> "int | None":
    """The exit code ``otto host`` gives for *got*, rendered as the command line renders it.

    ``None`` for an exception the verb does not frame as one line: it leaves the
    verb raised, for the command line's outer handler.
    """
    from otto.cli.invoke import RENDER_POLICY_KEY, render_leaf_value

    command, ctx = _host_verb(got)
    try:
        value = await command(ctx, cmd="true")
        render_leaf_value(value, ctx.meta.get(RENDER_POLICY_KEY))
    except typer.Exit as stop:
        return stop.exit_code
    except Exception as exc:
        if exc is not got:
            raise
        return None
    return 0


async def outcome_of(got: "CommandResult | BaseException") -> Outcome:
    """*got*, a returned result or a raised exception, as an :class:`Outcome`."""
    exit_code = await cli_exit_of(got)
    if isinstance(got, BaseException):
        code = getattr(got, "errno", None)
        return Outcome(type(got), None, None, None, False, exit_code, code)
    return Outcome(
        None,
        got.status.name,
        got.retcode,
        got.timed_out,
        got.output.startswith(LOST_TEXT),
        exit_code,
    )


class RoutesDisagree(AssertionError):  # noqa: N818 - named for what was found
    """Two routes given the same fault gave different outcomes; raised only by
    :func:`assert_routes_agree`."""


def assert_routes_agree(label: str, **routes: Outcome) -> None:
    """Raise :class:`RoutesDisagree` naming every field in which *routes* differ."""
    fields = [field.name for field in dataclasses.fields(Outcome)]
    differ = [name for name in fields if len({getattr(got, name) for got in routes.values()}) > 1]
    if differ:
        seen = {
            route: {name: getattr(got, name) for name in differ} for route, got in routes.items()
        }
        raise RoutesDisagree(f"{label}: the routes differ in {differ}: {seen}")


FAILED_STATUSES = frozenset({Status.Error.name, Status.Failed.name})
"""The statuses of a result that says the call failed: not a success, a skip or a decline."""


def assert_a_failure(label: str, got: Outcome) -> None:
    """*got* is a failure: raised, or a result whose status says the call failed."""
    assert got.raised is not None or got.status in FAILED_STATUSES, (
        f"{label}: the call did not fail: {got}"
    )


def answering_at(monkeypatch: pytest.MonkeyPatch, module: object, give: Any) -> "list[str]":
    """Replace *module*'s ``exec_own`` with a stand-in that answers each command with
    ``give(cmd)``; return the list of commands it is handed."""
    handed: list[str] = []

    async def exec_own(host: object, cmd: object, **options: object) -> CommandResult:
        handed.append(str(cmd))
        return give(str(cmd))

    monkeypatch.setattr(module, "exec_own", exec_own)
    return handed


def assert_handed_once(handed: "list[str]", command: str) -> None:
    """A seam stand-in was handed *command*, and only it, once."""
    assert handed == [command], f"the seam was handed {handed}, not [{command!r}]"


def dead_result(cmd: str) -> CommandResult:
    """*cmd*'s result from a session that died mid-command: the product's own lost result."""
    session = object.__new__(LocalSession)
    return ShellSession._lost_result(session, cmd, asyncio.IncompleteReadError(b"", None))


def timed_out(cmd: str) -> CommandResult:
    """*cmd*'s result from a command that outlasted a short timeout, having printed nothing."""
    return timed_out_result(cmd=cmd, timeout=0.05, output=ExecOutput())
