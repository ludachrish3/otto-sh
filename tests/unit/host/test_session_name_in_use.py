"""A session name is one session at a time, and a closed session never opens again.

``SessionManager.open_session`` refuses a name a live session holds, replaces
a dead one, and a handle's ``close()`` removes only its own registry entry. A
closed :class:`~otto.host.session.ShellSession` refuses every use, so a handle
kept past its close cannot quietly start a new shell.
"""

import asyncio
from contextlib import suppress

import pytest

from otto.host.errors import SessionNameInUseError
from otto.host.local_host import LocalHost
from otto.host.session import _NoTransport
from otto.result import CommandNotRunError
from tests._fixtures.loopback_servers import telnet_device, telnet_host
from tests.unit.host._sessions import _Factory, _StabilityFakeSession
from tests.unit.host.test_session_concurrency import _make_mgr


class _CountingFactory(_Factory):
    """``_Factory`` that counts every transport open and can hold or fail one session's.

    *hold* maps an instance id to an event its ``open_transport`` waits for
    (*entered* is set once it waits); *fail* names instance ids whose
    ``open_transport`` raises.
    """

    def __init__(
        self,
        *,
        hold: "dict[int, asyncio.Event] | None" = None,
        fail: "set[int] | None" = None,
        session_class: type[_StabilityFakeSession] = _StabilityFakeSession,
    ) -> None:
        super().__init__()
        self.transport_opens = 0
        self.hold = hold or {}
        self.fail = fail or set()
        self.entered = asyncio.Event()
        self.session_class = session_class

    def __call__(self) -> _StabilityFakeSession:
        session = self.session_class(instance_id=len(self.created) + 1)
        self.created.append(session)
        factory = self
        original = session.open_transport
        instance = session.instance_id

        async def counted() -> None:
            factory.transport_opens += 1
            if instance in factory.fail:
                raise RuntimeError(f"transport {instance} refused")
            if instance in factory.hold:
                factory.entered.set()
                await factory.hold[instance].wait()
            await original()

        session.open_transport = counted  # ty: ignore[invalid-assignment]
        return session


class _UnmarkedCloseSession(_StabilityFakeSession):
    """A session class whose own ``close`` never marks it closed, as one written for 0.21 does."""

    async def close(self) -> None:
        self._alive = False


@pytest.mark.asyncio
async def test_a_nested_open_of_one_name_is_refused_and_the_outer_session_lives() -> None:
    factory = _Factory()
    mgr = _make_mgr(factory)
    async with await mgr.open_session(name="aux") as outer:
        with pytest.raises(SessionNameInUseError) as refused:
            async with await mgr.open_session(name="aux"):
                raise AssertionError("the nested open was entered")
        assert outer.alive
        assert mgr._named_sessions["aux"] is outer
        assert (await outer.run("echo still")).status.is_ok
    message = str(refused.value)
    assert "'aux'" in message
    assert "host.close()" in message
    assert factory.created_count == 1
    await mgr.close_all()


@pytest.mark.asyncio
async def test_a_name_is_free_again_after_close() -> None:
    factory = _Factory()
    mgr = _make_mgr(factory)
    first = await mgr.open_session(name="aux")
    await first.close()
    assert "aux" not in mgr._named_sessions
    second = await mgr.open_session(name="aux")
    assert second is not first
    assert second.alive
    assert mgr._named_sessions["aux"] is second
    await mgr.close_all()


@pytest.mark.asyncio
async def test_a_stale_handle_close_leaves_the_replacement_registered_and_close_all_closes_it() -> (
    None
):
    factory = _Factory()
    mgr = _make_mgr(factory)
    stale = await mgr.open_session(name="aux")
    stale._session._alive = False  # the transport died; nothing closed it
    fresh = await mgr.open_session(name="aux")
    assert fresh is not stale

    await stale.close()

    assert mgr._named_sessions["aux"] is fresh, "the stale close removed the new entry"
    assert fresh.alive
    await mgr.close_all()
    assert not fresh.alive
    assert fresh._session._closed


@pytest.mark.asyncio
async def test_a_replaced_handle_says_it_was_replaced_and_reopens_nothing() -> None:
    factory = _CountingFactory()
    mgr = _make_mgr(factory)
    stale = await mgr.open_session(name="aux")
    stale._session._alive = False
    await mgr.open_session(name="aux")
    opens = factory.transport_opens

    with pytest.raises(RuntimeError, match=r"'aux' is closed; a newer session took its name") as e:
        await stale.run("echo hi")
    assert "the later open_session('aux') returned" in str(e.value)
    assert factory.transport_opens == opens, "the stale handle reopened a transport"
    await mgr.close_all()


@pytest.mark.asyncio
async def test_a_failed_replacement_leaves_the_old_handle_unreplaced_and_the_name_free() -> None:
    factory = _CountingFactory(fail={2})
    mgr = _make_mgr(factory)
    stale = await mgr.open_session(name="aux")
    stale._session._alive = False
    with pytest.raises(RuntimeError, match="transport 2 refused"):
        await mgr.open_session(name="aux")
    assert "aux" not in mgr._named_sessions

    with pytest.raises(RuntimeError, match=r"'aux' is closed") as e:
        await stale.run("echo hi")
    assert "newer" not in str(e.value)
    assert "open_session('aux') gives a new one" in str(e.value)

    fresh = await mgr.open_session(name="aux")
    assert fresh.alive
    assert mgr._named_sessions["aux"] is fresh
    await mgr.close_all()


@pytest.mark.asyncio
async def test_a_session_class_whose_close_does_not_mark_it_is_refused_after_close() -> None:
    factory = _CountingFactory(session_class=_UnmarkedCloseSession)
    mgr = _make_mgr(factory)
    handle = await mgr.open_session(name="aux")
    await handle.close()
    opens = factory.transport_opens
    with pytest.raises(
        RuntimeError, match=r"session 'aux' is closed: this handle cannot be used again"
    ):
        await handle.run("echo hi")
    assert factory.transport_opens == opens, "a closed session reopened its transport"

    stale = await mgr.open_session(name="aux")
    stale._session._alive = False
    await mgr.open_session(name="aux")
    with pytest.raises(RuntimeError, match="a newer session took its name"):
        await stale.run("echo hi")
    await mgr.close_all()


@pytest.mark.asyncio
async def test_an_internal_name_is_not_offered_for_reopening_by_name() -> None:
    mgr = _make_mgr(_Factory())
    handle = await mgr.open_session(name="__appshell_demo_abc123__")
    await handle.close()
    with pytest.raises(RuntimeError) as e:
        await handle.run("echo hi")
    assert "session is closed" in str(e.value)
    assert "__appshell_" not in str(e.value)
    assert "by name" not in str(e.value)


@pytest.mark.asyncio
async def test_a_dead_named_session_says_it_can_be_opened_again_by_name() -> None:
    mgr = _make_mgr(_Factory())
    handle = await mgr.open_session(name="aux")
    handle._session._alive = False
    handle._session._initialized = True
    with pytest.raises(
        RuntimeError,
        match=r"is not alive; open_session\('aux'\) gives a new session when the name is free",
    ):
        await handle.run("echo hi")
    await mgr.close_all()


@pytest.mark.asyncio
async def test_a_second_registration_under_a_cleared_lock_is_refused_and_its_session_closed() -> (
    None
):
    """close_all() clearing the per-name locks mid-open lets a second open in.

    The name is checked again just before the registration, so the later of
    the two is refused there and the session it built is closed.
    """
    gate = asyncio.Event()
    factory = _CountingFactory(hold={1: gate})
    mgr = _make_mgr(factory)
    slow = asyncio.create_task(mgr.open_session(name="aux"))
    await factory.entered.wait()  # the slow open holds the lock, inside its transport open
    await mgr.close_all()  # clears the lock the slow open holds
    fast = await mgr.open_session(name="aux")
    gate.set()
    with pytest.raises(SessionNameInUseError):
        await slow
    assert mgr._named_sessions["aux"] is fast
    assert fast.alive
    late = factory.created[0]
    assert late._closed, "the refused open's session was left open"
    await mgr.close_all()


@pytest.mark.asyncio
async def test_a_closed_local_handle_refuses_run_send_and_expect() -> None:
    host = LocalHost()
    try:
        handle = await host.open_session("aux")
        shell = handle._session
        await handle.close()
        for use in (
            lambda: handle.run("echo hi"),
            lambda: handle.send("echo hi"),
            lambda: handle.expect("hi", timeout=1),
        ):
            with pytest.raises(RuntimeError, match=r"session 'aux' is closed"):
                await use()
        assert shell._process is None, "a closed local session spawned a shell"
        assert "aux" not in host._session_mgr._named_sessions
    finally:
        await host.close()


@pytest.mark.asyncio
async def test_a_closed_ssh_handle_refuses_run_send_and_expect(piped) -> None:
    host, conn = piped
    handle = await host.open_session("aux")
    asked = len(conn.asked)
    await handle.close()
    for use in (
        lambda: handle.run("echo hi"),
        lambda: handle.send("echo hi"),
        lambda: handle.expect("hi", timeout=1),
    ):
        with pytest.raises(RuntimeError, match=r"session 'aux' is closed"):
            await use()
    assert len(conn.asked) == asked, "a closed ssh session asked for a channel"


@pytest.mark.asyncio
@pytest.mark.timeout(60)
async def test_a_closed_telnet_handle_refuses_run_send_and_expect() -> None:
    async with telnet_device(["accept", "accept", "accept"]) as (port, device):
        host = telnet_host(port)
        try:
            handle = await host.open_session("aux")
            connections = device.connections
            await handle.close()
            for use in (
                lambda: handle.run("echo hi"),
                lambda: handle.send("echo hi"),
                lambda: handle.expect("hi", timeout=1),
            ):
                with pytest.raises(RuntimeError, match=r"session 'aux' is closed"):
                    await use()
            assert device.connections == connections, "a closed telnet session dialled again"
        finally:
            await host.close()


class _RaisingClose(_StabilityFakeSession):
    async def close(self) -> None:
        raise OSError("close failed")


class _CountedLevel(_StabilityFakeSession):
    def __init__(self, instance_id: int) -> None:
        super().__init__(instance_id)
        self.closes: list[str] = []

    async def close(self) -> None:
        self.closes.append("base")
        await super().close()


class _CountedTop(_CountedLevel):
    async def close(self) -> None:
        self.closes.append("top")
        await super().close()


class _NoOwnClose(_StabilityFakeSession):
    """Defines no ``close`` of its own."""


class _CloseMixin:
    async def close(self) -> None:
        self.mixin_closed = True


class _MixinFirst(_CloseMixin, _StabilityFakeSession):
    """A mixin's ``close`` listed before the session class."""


async def _closed_and_refused(session: _StabilityFakeSession) -> None:
    await session._ensure_initialized()
    with suppress(OSError):
        await session.close()
    assert session._closed
    with pytest.raises(RuntimeError, match="session is closed"):
        await session.run_cmd(cmd="echo hi", timeout=1)


@pytest.mark.asyncio
async def test_a_close_that_raises_still_latches() -> None:
    session = _RaisingClose(instance_id=1)
    await session._ensure_initialized()
    with pytest.raises(OSError, match="close failed"):
        await session.close()
    assert session._closed
    with pytest.raises(RuntimeError, match="session is closed"):
        await session.run_cmd(cmd="echo hi", timeout=1)


@pytest.mark.asyncio
async def test_a_super_close_chain_latches_and_closes_once_per_level() -> None:
    session = _CountedTop(instance_id=1)
    await _closed_and_refused(session)
    assert session.closes == ["top", "base"]


@pytest.mark.asyncio
async def test_a_subclass_without_its_own_close_latches() -> None:
    await _closed_and_refused(_NoOwnClose(instance_id=1))


@pytest.mark.asyncio
async def test_a_mixin_close_listed_first_latches() -> None:
    session = _MixinFirst(instance_id=1)
    await _closed_and_refused(session)
    assert session.mixin_closed  # ty: ignore[unresolved-attribute]


@pytest.mark.asyncio
async def test_a_dry_run_session_keeps_declining_after_close() -> None:
    session = _NoTransport("h")
    await session.close()
    assert not session._closed
    with pytest.raises(CommandNotRunError):
        await session.send("echo hi")
    with pytest.raises(CommandNotRunError):
        await session.send("echo hi")
