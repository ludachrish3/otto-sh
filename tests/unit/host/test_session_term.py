"""Every session otto opens on a terminal gives its programs the same terminal type (#1889).

:data:`~otto.host.terminal_mapping.SESSION_TERM` is the one decision; each
transport carries it its own way. An ssh session asks for a pty of that
type, a container's session sets it with ``docker exec -e`` (``-t`` alone
sets ``TERM=xterm`` in the container), and the local terminal relay runs its
shell with it, whatever otto's own ``TERM`` is. A program that sees a richer
terminal colours and redraws its prompt, and otto's prompt match then never
sees the plain text it waits for (Python 3.13's REPL never prompted in a
container).
"""

import shlex
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from otto.host import _pty_relay
from otto.host.local_host import LocalHost
from otto.host.session import SshSession, _DockerSshSession
from otto.host.terminal_mapping import SESSION_TERM


def _connection() -> SimpleNamespace:
    """An asyncssh connection whose channels are never read: only how they open matters."""
    process = SimpleNamespace(stdout=SimpleNamespace(read=AsyncMock(return_value=b"")))
    return SimpleNamespace(create_process=AsyncMock(return_value=process))


def test_the_session_terminal_is_a_dumb_one() -> None:
    assert SESSION_TERM == "dumb"


@pytest.mark.asyncio
async def test_an_ssh_session_asks_for_a_pty_of_the_session_terminal() -> None:
    conn = _connection()
    await SshSession(conn).open_transport()
    assert conn.create_process.await_args.kwargs["term_type"] == SESSION_TERM


@pytest.mark.asyncio
@pytest.mark.parametrize("user", [None, "app"])
async def test_a_container_session_sets_the_session_terminal_in_the_container(
    user: str | None,
) -> None:
    conn = _connection()

    async def provide():
        return conn

    await _DockerSshSession(provide, lambda: "cid123", user=user).open_transport()
    (opening,) = conn.create_process.await_args.args
    argv = shlex.split(opening)
    # `-t` without `-e TERM=` would leave docker's TERM=xterm in the container.
    assert argv[:3] == ["docker", "exec", "-it"]
    assert argv[argv.index("-e") + 1] == f"TERM={SESSION_TERM}"
    assert argv[-2:] == ["cid123", "sh"]
    assert ("-u" in argv) == (user is not None)
    # The ssh pty under it is the session terminal too.
    assert conn.create_process.await_args.kwargs["term_type"] == SESSION_TERM


@pytest.mark.skipif(sys.platform == "win32", reason="no pseudo-terminals on Windows")
@pytest.mark.asyncio
async def test_a_local_terminal_session_sees_the_session_terminal_whatever_otto_s_own_is(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TERM", "xterm-256color")
    host = LocalHost()
    try:
        async with host.open_session("term") as session:
            assert session.reads_a_terminal
            seen = (await session.run("echo $TERM")).only.output
    finally:
        await host.close()
    assert seen == SESSION_TERM


@pytest.mark.skipif(sys.platform == "win32", reason="no pseudo-terminals on Windows")
def test_the_relay_runs_its_command_with_the_terminal_type_it_is_given() -> None:
    import subprocess

    done = subprocess.run(
        [sys.executable, "-I", _pty_relay.__file__, "1.0", "vt100", "sh", "-c", "echo $TERM"],
        input=b"",
        capture_output=True,
        timeout=60,
        check=False,
        env={"PATH": "/usr/bin:/bin", "TERM": "xterm"},
    )
    assert done.returncode == 0
    assert done.stdout.split(b"\n", 1)[1].strip() == b"vt100"
