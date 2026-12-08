"""``host.open_session`` is awaited or entered with ``async with``, on every host (#1539).

What it returns is an :class:`~otto.utils.AwaitableContext`: awaited, the
session the caller closes; entered, the same session, closed when the block
ends, also when the block raises. A project host whose own ``open_session`` is
a plain ``async def`` gets both spellings from :class:`BaseHost`.
"""

import asyncio
import functools
import gc
import inspect
import warnings
from unittest.mock import AsyncMock, MagicMock

import pytest
from typing_extensions import Self

from otto.host.element import Element
from otto.host.embedded_host import ZephyrHost
from otto.host.local_host import LocalHost
from otto.host.session import DeclinedSession
from otto.logger.mode import LogMode
from otto.utils import AwaitableContext, Status
from tests.conftest import active_context
from tests.unit.host.test_session_policy_one_place import BUILDERS


def _zephyr() -> ZephyrHost:
    return ZephyrHost(ip="192.0.2.1", element=Element(name="z"), log=LogMode.QUIET)


FAMILIES = {**BUILDERS, "embedded": _zephyr}


class _Session:
    """A session handle that records its closes; enters as itself, as HostSession does."""

    def __init__(self) -> None:
        self.closes = 0

    async def close(self) -> None:
        self.closes += 1

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()


def _live(host, monkeypatch) -> _Session:
    """Wire *host*'s live arm to a manager that opens one recording session."""
    session = _Session()
    manager = MagicMock()
    manager.open_session = AsyncMock(return_value=session)
    monkeypatch.setattr(host, "_prepare_live_session", AsyncMock())
    monkeypatch.setattr(host, "_live_session_mgr", lambda: manager)
    return session


class _BoomError(Exception):
    pass


async def _raise_inside(host, *, awaited: bool) -> None:
    """Raise from inside the block of either ``async with`` form."""
    if awaited:
        async with await host.open_session("aux"):
            raise _BoomError
    async with host.open_session("aux"):
        raise _BoomError


# ---------------------------------------------------------------------------
# Every family, both forms
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", sorted(FAMILIES))
async def test_async_with_closes_the_session_when_the_block_ends(kind, monkeypatch):
    host = FAMILIES[kind]()
    session = _live(host, monkeypatch)
    async with host.open_session("aux") as opened:
        assert opened is session
        assert session.closes == 0
    assert session.closes == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", sorted(FAMILIES))
async def test_async_with_await_closes_the_session_when_the_block_ends(kind, monkeypatch):
    host = FAMILIES[kind]()
    session = _live(host, monkeypatch)
    async with await host.open_session("aux") as opened:
        assert opened is session
    assert session.closes == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", sorted(FAMILIES))
@pytest.mark.parametrize("awaited", [False, True], ids=["entered", "awaited-then-entered"])
async def test_a_raising_block_closes_the_session_and_keeps_its_exception(
    kind, awaited, monkeypatch
):
    host = FAMILIES[kind]()
    session = _live(host, monkeypatch)
    with pytest.raises(_BoomError):
        await _raise_inside(host, awaited=awaited)
    assert session.closes == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", sorted(FAMILIES))
async def test_awaiting_alone_leaves_closing_to_the_caller(kind, monkeypatch):
    host = FAMILIES[kind]()
    session = _live(host, monkeypatch)
    opened = await host.open_session("aux")
    assert opened is session
    assert session.closes == 0
    await opened.close()
    assert session.closes == 1


@pytest.mark.asyncio
async def test_a_real_local_session_runs_and_is_closed_by_the_block():
    host = LocalHost()
    try:
        async with host.open_session("ctx") as session:
            result = (await session.run("echo ctx_test")).only
            assert result.status == Status.Success
            assert "ctx_test" in result.output
        assert not session.alive
    finally:
        await host.close()


# ---------------------------------------------------------------------------
# A dry run's DeclinedSession
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", sorted(FAMILIES))
async def test_a_dry_run_enters_and_leaves_the_declined_session(kind):
    host = FAMILIES[kind]()
    with active_context(dry_run=True):
        async with host.open_session("aux") as declined:
            assert isinstance(declined, DeclinedSession)
        async with await host.open_session("aux") as declined:
            assert isinstance(declined, DeclinedSession)
        with pytest.raises(_BoomError):
            async with host.open_session("aux"):
                raise _BoomError


# ---------------------------------------------------------------------------
# A project host's own async def open_session
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_custom_host_s_async_def_open_session_gets_both_forms():
    session = _Session()
    calls: list[str] = []

    class ProjectHost(LocalHost):
        async def open_session(self, name, *, terminal=None):
            calls.append(name)
            return session

    host = ProjectHost()
    async with host.open_session("a") as opened:
        assert opened is session
    assert session.closes == 1
    async with await host.open_session("b"):
        pass
    assert session.closes == 2
    assert await host.open_session("c") is session
    assert calls == ["a", "b", "c"]
    assert ProjectHost.open_session.__name__ == "open_session"


@pytest.mark.asyncio
async def test_a_custom_override_that_awaits_the_base_still_works(monkeypatch):
    class ProjectHost(LocalHost):
        async def open_session(self, name, *, terminal=None):
            return await super().open_session(name, terminal=terminal)

    host = ProjectHost()
    session = _live(host, monkeypatch)
    async with host.open_session("aux") as opened:
        assert opened is session
    assert session.closes == 1


# ---------------------------------------------------------------------------
# AwaitableContext itself
# ---------------------------------------------------------------------------


async def _open(session: _Session) -> _Session:
    return session


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", sorted(FAMILIES))
async def test_what_took_the_coroutine_before_still_takes_it(kind, monkeypatch):
    """``create_task`` wants a coroutine, and ``gather`` an awaitable: both still work."""
    host = FAMILIES[kind]()
    session = _live(host, monkeypatch)
    assert await asyncio.create_task(host.open_session("a")) is session
    assert await asyncio.gather(host.open_session("b")) == [session]


@pytest.mark.asyncio
async def test_awaitable_context_is_used_once_like_its_coroutine():
    pending = AwaitableContext(_open(_Session()))
    await pending
    with pytest.raises(RuntimeError, match="cannot reuse already awaited coroutine"):
        await pending


def test_a_call_neither_awaited_nor_entered_draws_the_never_awaited_warning():
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        AwaitableContext(_open(_Session()))
        gc.collect()
    assert any(
        issubclass(w.category, RuntimeWarning) and "was never awaited" in str(w.message)
        for w in caught
    )


# ---------------------------------------------------------------------------
# Review follow-ups: cancellation, deeper and decorated overrides, close twice
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", sorted(FAMILIES))
async def test_a_cancelled_block_closes_the_session(kind, monkeypatch):
    host = FAMILIES[kind]()
    session = _live(host, monkeypatch)
    entered = asyncio.Event()

    async def hold() -> None:
        async with host.open_session("aux"):
            entered.set()
            await asyncio.Event().wait()

    task = asyncio.create_task(hold())
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert session.closes == 1


@pytest.mark.asyncio
async def test_an_override_two_levels_down_that_awaits_super_gets_both_forms(monkeypatch):
    class Parent(LocalHost):
        async def open_session(self, name, *, terminal=None):
            return await super().open_session(name, terminal=terminal)

    class Child(Parent):
        async def open_session(self, name, *, terminal=None):
            return await super().open_session(name, terminal=terminal)

    host = Child()
    session = _live(host, monkeypatch)
    async with host.open_session("aux") as opened:
        assert opened is session
    assert await host.open_session("again") is session
    assert session.closes == 1


@pytest.mark.asyncio
async def test_a_slotted_dataclass_override_is_wrapped_once():
    """``dataclass(slots=True)`` builds the class again; the override is not wrapped twice."""
    from dataclasses import dataclass

    session = _Session()

    @dataclass(slots=True, kw_only=True)
    class ProjectHost(LocalHost):
        async def open_session(self, name, *, terminal=None):
            return session

    # One wrapper over the override: what it wraps is the coroutine function itself.
    assert inspect.iscoroutinefunction(ProjectHost.open_session.__wrapped__)
    async with ProjectHost().open_session("aux") as opened:
        assert opened is session
    assert session.closes == 1


@pytest.mark.asyncio
async def test_a_decorated_async_override_gets_both_forms():
    """A sync decorator (tracing, retry) around an ``async def`` still returns a coroutine."""
    session = _Session()
    traced: list[str] = []

    def trace(fn):
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            traced.append(fn.__name__)
            return fn(*args, **kwargs)

        return wrapper

    class ProjectHost(LocalHost):
        @trace
        async def open_session(self, name, *, terminal=None):
            return session

    async with ProjectHost().open_session("aux") as opened:
        assert opened is session
    assert session.closes == 1
    assert traced == ["open_session"]


@pytest.mark.asyncio
async def test_closing_twice_stays_safe():
    host = LocalHost()
    try:
        session = await host.open_session("twice")
        async with session:
            pass
        await session.close()
        assert not session.alive
    finally:
        await host.close()


def test_conformance_accepts_an_async_override_and_reports_a_staticmethod():
    from otto.testing import assert_host_conforms

    class Wrapped(LocalHost):
        async def open_session(self, name, *, terminal=None):
            return _Session()

    class Static(LocalHost):
        @staticmethod
        async def open_session(name, *, terminal=None):
            return _Session()

    assert_host_conforms(Wrapped)
    with pytest.raises(AssertionError, match=r"open_session: must return an AwaitableContext"):
        assert_host_conforms(Static)


# ---------------------------------------------------------------------------
# open_session(name, user=...) on a family that switches users
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_open_session_with_a_user_opens_then_switches_on_the_manager(monkeypatch):
    """Every family but a container: the manager opens the session and switches it."""
    host = LocalHost()
    manager = MagicMock()
    manager.open_session = AsyncMock(return_value="session")
    monkeypatch.setattr(host, "_live_session_mgr", lambda: manager)
    assert await host.open_session("aux", user="app") == "session"
    assert await host.open_session("plain") == "session"
    assert [c.kwargs for c in manager.open_session.await_args_list] == [
        {"name": "aux", "as_user": "app"},
        {"name": "plain"},
    ]


@pytest.mark.asyncio
async def test_a_dry_run_open_session_refuses_a_user_it_would_switch_to():
    from otto.result import CommandNotRunError
    from tests.conftest import active_context

    host = LocalHost()
    login = host.configured_login_user()
    with active_context(dry_run=True):
        with pytest.raises(CommandNotRunError):
            await host.open_session("aux", user=f"{login}x")
        declined = await host.open_session("own", user=login)
    assert declined.current_user == login


@pytest.mark.asyncio
async def test_an_open_session_hook_written_before_user_still_opens(monkeypatch):
    """``user`` reaches ``_open_session`` only when given, so an older override keeps working."""
    calls: list[tuple[str, object]] = []

    class OlderHook(LocalHost):
        async def _open_session(self, name, *, terminal):
            calls.append((name, terminal))
            return _Session()

    host = OlderHook()
    async with host.open_session("aux"):
        pass
    assert calls == [("aux", None)]


@pytest.mark.asyncio
@pytest.mark.parametrize("own_login", [True, False], ids=["own-ssh-login", "switch"])
async def test_a_dry_run_refuses_only_a_user_the_manager_would_switch_to(monkeypatch, own_login):
    """The refusal asks the manager's own question: a user with a direct ssh
    credential is opened over their own login, with no switch to refuse."""
    from otto.result import CommandNotRunError
    from tests.conftest import active_context

    host = LocalHost()
    mgr = host._session_mgr
    monkeypatch.setattr(mgr, "can_ssh_as", lambda *, user: own_login and user == "alice")
    assert mgr._opens_by_switch(as_user="alice") is not own_login
    with active_context(dry_run=True):
        if own_login:
            declined = await host.open_session("aux", user="alice")
            assert declined.current_user == host.configured_login_user()
        else:
            with pytest.raises(CommandNotRunError):
                await host.open_session("aux", user="alice")
