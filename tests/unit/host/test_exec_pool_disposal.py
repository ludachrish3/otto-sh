"""A pooled ``exec`` session otto stops on purpose is closed quietly (issue #1894).

A command otto gives up on (a timeout, a cancel) on a pooled session is
stopped and the session left dead by design (``ExecInput.disposable``), so
:meth:`~otto.host.session.SessionManager._release_pooled` closes it. That
disposal is not a fault and logs at DEBUG; a session lost any other way
still warns.
"""

import asyncio
import logging
from types import SimpleNamespace
from typing import cast

import pytest

from otto.host.command_frame import ExecInput
from otto.host.connections import ConnectionManager
from otto.host.session import SessionManager
from otto.logger.mode import LogMode
from tests.unit.host._sessions import _StabilityFakeSession, session_manager
from tests.unit.host.test_session import idle_exec_sessions

_WARNING = "not pooling exec session"


class _SwallowingSession(_StabilityFakeSession):
    """Fake whose framed commands are never answered, and which counts its closes."""

    def __init__(self, instance_id: int, typed: asyncio.Event) -> None:
        super().__init__(instance_id)
        self.closes = 0
        self.typed = typed

    async def write_transport(self, data: str) -> None:
        if self._begin_marker in data:
            self.typed.set()
            return  # the reply the command waits for never comes
        await super().write_transport(data=data)

    async def close(self) -> None:
        self.closes += 1
        await super().close()


class _Factory:
    """Builds the swallowing fakes; ``typed`` is set once any of them is sent a command."""

    def __init__(self) -> None:
        self.created: list[_SwallowingSession] = []
        self.typed = asyncio.Event()

    def __call__(self) -> _SwallowingSession:
        session = _SwallowingSession(instance_id=len(self.created) + 1, typed=self.typed)
        self.created.append(session)
        return session


def _manager(factory: _Factory) -> SessionManager:
    return session_manager(
        connections=cast("ConnectionManager", SimpleNamespace(term="telnet")),
        session_factory=factory,
    )


def _pool_records(caplog: pytest.LogCaptureFixture, level: int) -> list[logging.LogRecord]:
    """The pool's not-pooling records logged at *level* or above."""
    return [r for r in caplog.records if _WARNING in r.getMessage() and r.levelno >= level]


def _pooled_exec_input() -> ExecInput:
    """What every real ``exec`` carries: without one the pooled session is not disposable."""
    return ExecInput(stdin_eof=False)


@pytest.mark.asyncio
@pytest.mark.timeout(60)
async def test_a_timed_out_pooled_exec_is_closed_without_a_warning(caplog) -> None:
    """A command that ran out of budget leaves its session closed, logged at DEBUG."""
    factory = _Factory()
    mgr = _manager(factory)
    with caplog.at_level(logging.DEBUG):
        result = await mgr.exec_pooled(
            cmd="sleep 100", timeout=0.01, log=LogMode.NORMAL, exec_input=_pooled_exec_input()
        )

    assert result.timed_out
    (session,) = factory.created
    assert session.closes >= 1, "the stopped session was not closed"
    assert idle_exec_sessions(mgr) == []
    assert _pool_records(caplog, logging.WARNING) == []
    assert _pool_records(caplog, logging.DEBUG), "the disposal is still logged, at DEBUG"


@pytest.mark.asyncio
@pytest.mark.timeout(60)
async def test_a_cancelled_pooled_exec_is_closed_without_a_warning(caplog) -> None:
    """A command cancelled mid-flight (a reaped nc listener) leaves its session closed quietly."""
    factory = _Factory()
    mgr = _manager(factory)
    with caplog.at_level(logging.DEBUG):
        task = asyncio.ensure_future(
            mgr.exec_pooled(
                cmd="nc -l 9000", timeout=60.0, log=LogMode.NORMAL, exec_input=_pooled_exec_input()
            )
        )
        await factory.typed.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    (session,) = factory.created
    assert session.closes >= 1, "the stopped session was not closed"
    assert idle_exec_sessions(mgr) == []
    assert _pool_records(caplog, logging.WARNING) == []


@pytest.mark.asyncio
@pytest.mark.timeout(60)
async def test_a_pooled_session_lost_unexpectedly_still_warns(caplog) -> None:
    """A session that died without otto stopping it (a lost transport) is closed with a WARNING."""
    factory = _Factory()
    mgr = _manager(factory)
    session = await mgr._acquire_exec_session(user=None, plain=False)
    session._session._alive = False  # the transport went away: nothing otto did
    with caplog.at_level(logging.DEBUG):
        await mgr._release_pooled(session, mgr._pool_key(None), plain=False)

    assert factory.created[0].closes >= 1
    assert idle_exec_sessions(mgr) == []
    assert len(_pool_records(caplog, logging.WARNING)) == 1
