"""Raw access to a bed console with NO otto console code: the wiring proof and the failure setups.

A bed console is a telnet listener on a console SERVER (ser2net on test1, a
QEMU ``-serial telnet:`` on test4), usually bound where only an SSH forward
into the server reaches it. :func:`raw_console` opens exactly that with
asyncssh + telnetlib3 and nothing of otto's, so a test built on it proves the
wiring, and the fail-loudly tests can put a line into a state (logged in and
abandoned, held by another client) that otto must then refuse.

Every helper here releases the line on every path: a console is
single-client, and a leaked connection makes the next test's otto see
``busy``.

Every connection here PROVES it holds the line before it is handed out
(:func:`_hold`): it types a CR and needs an answer. A console server that
refuses a second client (ser2net's ``max-connections: 1``) closes the
connection at once, which looks like a held line until something is read,
so a refused connection is retried within a bound and then fails HERE,
naming the line, never letting a test act on a line it does not hold
(#2124).
"""

import asyncio
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import asyncssh
import telnetlib3
from pydantic import SecretStr

from otto.host.login_proxy import Cred
from otto.utils import WaitTimeoutError, strip_escape_sequences, wait_for_async
from tests._fixtures.labdata import host_data

_CONNECT_TIMEOUT = 20.0
_HOLD_TIMEOUT = 45.0
"""How long :func:`_hold` keeps retrying a connection the line does not answer."""
_ANSWER_TIMEOUT = 12.0
"""How long one connection waits for the line's answer to its CR (a ``login``
still in its failed-attempt delay answers only after it)."""
_SHELL_PROMPT = re.compile(rb"[$#] ?$")


def _at_shell_prompt(out: bytes) -> bool:
    return _SHELL_PROMPT.search(out.rstrip(b"\r\n")) is not None


def strip_ansi_bytes(out: bytes) -> bytes:
    """*out* without ANSI CSI sequences (a getty may colour its issue banner)."""
    return strip_escape_sequences(out)


@dataclass
class RawLine:
    """One raw telnet connection to a console port, proven to hold the line.

    *answer* is what the line answered the CR that proved it (see
    :func:`_hold`), read as :func:`nudge` reads it: the line's state when
    it was taken.
    """

    reader: Any
    writer: Any
    answer: bytes = b""


def server_cred(server: str) -> Cred:
    """The cred the raw helper tunnels into console server *server* as (its first)."""
    return Cred(**host_data(server)["creds"][0])


async def _hold(where: str, connect: Callable[[], Awaitable[tuple[Any, Any]]]) -> RawLine:
    """Open a telnet connection with *connect* and prove it holds the line at *where*.

    A connection holds the line once the line answers a CR with any byte.
    One the console server closes (a single-client line still held by
    someone else, or only just released) or never answers is dropped and
    opened again, until :data:`_HOLD_TIMEOUT`; then this fails, naming
    *where* and what the last attempt saw.
    """
    held: list[RawLine] = []
    last = "no attempt finished"

    async def attempt() -> bool:
        nonlocal last
        reader, writer = await connect()
        line = RawLine(reader, writer)
        try:
            line.answer = await nudge(line, _ANSWER_TIMEOUT)
        except BaseException:
            writer.close()
            raise
        if line.answer:
            held.append(line)
            return True
        writer.close()
        last = "closed at once" if reader.at_eof() else f"silent for {_ANSWER_TIMEOUT:g}s"
        return False

    try:
        await wait_for_async(attempt, _HOLD_TIMEOUT, interval=1.0, on_timeout=lambda: last)
    except WaitTimeoutError as exc:
        raise AssertionError(
            f"the raw holder never held the console at {where} within {_HOLD_TIMEOUT:g}s: "
            f"every connection was closed or went unanswered (last: {exc})"
        ) from exc
    return held[0]


@asynccontextmanager
async def raw_console(
    server_ip: str, user: str, password: SecretStr | None, port: int
) -> AsyncIterator[RawLine]:
    """Telnet to ``localhost:<port>`` INSIDE *server_ip* through an SSH local forward.

    Yields only once the connection holds the line (:func:`_hold`). On exit
    the telnet connection is dropped WITHOUT logging out (a serial line
    keeps whatever shell it has), then the forward and the SSH connection
    close.
    """
    conn = await asyncssh.connect(
        server_ip,
        username=user,
        password=password.get_secret_value() if password is not None else None,
        known_hosts=None,
        connect_timeout=_CONNECT_TIMEOUT,
    )
    try:
        listener = await conn.forward_local_port("127.0.0.1", 0, "localhost", port)
        try:
            line = await _hold(
                f"{server_ip} (localhost:{port})",
                lambda: telnetlib3.open_connection(
                    "127.0.0.1",
                    listener.get_port(),
                    encoding=False,
                    connect_timeout=_CONNECT_TIMEOUT,
                ),
            )
            try:
                yield line
            finally:
                line.writer.close()
        finally:
            listener.close()
    finally:
        conn.close()
        await conn.wait_closed()


@asynccontextmanager
async def raw_direct(ip: str, port: int) -> AsyncIterator[RawLine]:
    """Telnet straight to ``ip:port``: the ``dial: direct`` path, with no tunnel.

    Yields only once the connection holds the line (:func:`_hold`).
    """
    line = await _hold(
        f"{ip}:{port}",
        lambda: telnetlib3.open_connection(
            ip, port, encoding=False, connect_timeout=_CONNECT_TIMEOUT
        ),
    )
    try:
        yield line
    finally:
        line.writer.close()


async def collect(
    line: RawLine,
    timeout: float = 8.0,
    until: Callable[[bytes], bool] | None = None,
) -> bytes:
    """Read for up to *timeout* seconds.

    Stops early once *until* holds for what was read, or (with no *until*)
    once the line has gone quiet for 1 s after the first byte, or at EOF.
    """
    buf = b""
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while (left := end - loop.time()) > 0:
        try:
            chunk = await asyncio.wait_for(line.reader.read(4096), min(1.0, left))
        except asyncio.TimeoutError:
            if buf and until is None:
                break
            continue
        if not chunk:
            break
        buf += chunk
        if until is not None and until(buf):
            break
    return buf


async def nudge(line: RawLine, timeout: float = 8.0) -> bytes:
    """Write CR and collect what the line answers (see :func:`collect`)."""
    line.writer.write(b"\r")
    return await collect(line, timeout)


_LOGIN_PROMPT = re.compile(rb"login: ?$")
_PASSWORD_PROMPT = re.compile(rb"[Pp]assword: ?$")


def ends_at_login(out: bytes) -> bool:
    """Whether *out* (ANSI-stripped, line ends trimmed) ends at a login prompt."""
    return _LOGIN_PROMPT.search(strip_ansi_bytes(out).rstrip(b"\r\n")) is not None


def _ends_at_a_prompt(out: bytes) -> bool:
    tail = strip_ansi_bytes(out).rstrip(b"\r\n")
    return _LOGIN_PROMPT.search(tail) is not None or _PASSWORD_PROMPT.search(tail) is not None


async def console_answer(server: str, port: int, timeout: float = 12.0) -> bytes:
    """What the console on *server*:*port* answers a CR with.

    The answer to the CR that proved the hold (:attr:`RawLine.answer`), read
    on until it ends at a login or password prompt, or for *timeout* more (a
    ``login`` still in its failed-attempt delay answers only after it).
    """
    cred = server_cred(server)
    async with raw_console(host_data(server)["ip"], cred.login, cred.password, port) as line:
        if _ends_at_a_prompt(line.answer):
            return line.answer
        return line.answer + await collect(line, timeout, _ends_at_a_prompt)


async def login_and_abandon(
    server: str, port: int, login: str, login_password: SecretStr | None
) -> None:
    """Log in over raw telnet and DROP the connection: the line keeps its shell.

    Asserts each step (login prompt, password prompt, shell prompt) so a
    test that relies on the abandoned shell fails HERE, naming the step,
    rather than later on an unexplained otto error. No message quotes the
    password.
    """
    cred = server_cred(server)
    async with raw_console(host_data(server)["ip"], cred.login, cred.password, port) as line:
        out = line.answer
        assert b"login:" in out, f"{server}:{port}: no login prompt before the setup login: {out!r}"
        line.writer.write(login.encode() + b"\r")
        out = await collect(line, 10.0, lambda b: b"assword:" in b)
        assert b"assword:" in out, f"{server}:{port}: no password prompt after {login!r}: {out!r}"
        secret = login_password.get_secret_value().encode() if login_password else b""
        line.writer.write(secret + b"\r")
        out = await collect(line, 15.0, _at_shell_prompt)
        shown = strip_ansi_bytes(out).replace(secret, b"***") if secret else strip_ansi_bytes(out)
        assert _at_shell_prompt(out), (
            f"{server}:{port}: {login!r} reached no shell prompt: {shown!r}"
        )
