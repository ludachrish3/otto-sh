"""An SSH session channel that the server never opens fails within the readiness deadline (#2036).

``conn.create_process`` waits for the server to confirm the channel with no
bound of its own. On the bed, an sshd paused for 150 s (SIGSTOP; the stand-in
for a guest starved on a loaded host) held a pooled exec's open for the whole
pause: no command timeout, no readiness deadline, and every nc control-plane
exec that needed a fresh session waited with it. A conformance item hung that
way in labq ticket 284.

The fake connection here answers nothing: its ``create_process`` waits until
the test ends. Both entry points that open an ssh shell, a host's exec (its
session open) and the interactive login, get the same connection and must
fail with the same named ``ConnectionError`` within the deadline.

Proven red: with ``open_ssh_process`` replaced by a bare
``conn.create_process`` both cases run into the outer ``wait_for`` (the open
waits forever).
"""

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from otto.host import interact
from otto.host.session import ShellSession, open_ssh_process
from otto.logger.mode import LogMode

pytestmark = pytest.mark.asyncio

_DEADLINE = 0.3
# Far above what the bounded open takes (two attempts and the retry's pause),
# far below forever: a wait that outlives it is the hang this file pins.
_OUTER = 15.0


class _Unanswered:
    """``create_process`` that never returns, as on an sshd that is stopped or starved."""

    def __init__(self) -> None:
        self.opens = 0
        self._never = asyncio.Event()

    async def create_process(self, *args: Any, **kwargs: Any) -> Any:
        self.opens += 1
        await self._never.wait()
        raise AssertionError("unreachable")


async def test_the_shared_open_names_the_stall_at_its_deadline() -> None:
    conn = _Unanswered()
    loop = asyncio.get_running_loop()
    started = loop.time()
    stalled = r"box: .*did not open a session channel within 0\.3s"
    with pytest.raises(ConnectionError, match=stalled):
        await open_ssh_process(conn, deadline=_DEADLINE, what="box")
    assert loop.time() - started < _OUTER


async def test_an_exec_whose_session_channel_never_opens_fails_instead_of_hanging(
    piped, monkeypatch
) -> None:
    host, _real = piped
    conn = _Unanswered()
    host._connections.ssh.return_value = conn
    monkeypatch.setattr(ShellSession, "_init_timeout", _DEADLINE)
    outcome: Any
    try:
        outcome = await asyncio.wait_for(
            host.exec("true", timeout=30.0, log=LogMode.QUIET), timeout=_OUTER
        )
    except ConnectionError as exc:
        outcome = exc
    assert conn.opens >= 1
    text = str(outcome) if isinstance(outcome, BaseException) else outcome.output
    assert "did not open a session channel" in text, outcome


async def test_an_interactive_login_whose_channel_never_opens_fails_instead_of_hanging() -> None:
    conn = _Unanswered()
    with pytest.raises(ConnectionError, match=r"did not open a session channel within 0\.3s"):
        await asyncio.wait_for(
            interact.run_ssh_login(conn=conn, host_name="box", open_deadline=_DEADLINE),
            timeout=_OUTER,
        )
    assert conn.opens == 1


async def test_the_open_without_a_deadline_of_its_own_takes_the_readiness_default(
    monkeypatch,
) -> None:
    """``open_deadline=None`` is the class default, as a session's is."""
    monkeypatch.delenv("OTTO_INIT_TIMEOUT", raising=False)
    monkeypatch.setattr(ShellSession, "_init_timeout", _DEADLINE)
    conn = SimpleNamespace(create_process=_Unanswered().create_process)
    with pytest.raises(ConnectionError, match=r"within 0\.3s"):
        await asyncio.wait_for(interact.run_ssh_login(conn=conn, host_name="box"), timeout=_OUTER)
