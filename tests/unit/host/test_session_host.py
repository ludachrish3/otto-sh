"""Every session handle knows the host it belongs to (``HostSession.host``)."""

import gc
import weakref

import pytest
from typing_extensions import override

from otto.host.command_frame import BashFrame, ZephyrFrame
from otto.host.element import Element
from otto.host.embedded_host import ZephyrHost
from otto.host.local_host import LocalHost
from otto.host.login_proxy import Cred
from otto.host.session import DeclinedSession, HostSession
from otto.host.session_setup import SESSION_SETUPS, SessionSetup, register_session_setup
from otto.host.unix_host import UnixHost
from otto.logger.mode import LogMode
from tests._fixtures.dialect_shell import DialectSession, DialectShell
from tests.conftest import active_context
from tests.unit.host._sessions import session_manager
from tests.unit.host.test_interact_session_setup import _Console, _login_over_a_console


def _local() -> LocalHost:
    return LocalHost(log=LogMode.QUIET)


def _unix(**kwargs) -> UnixHost:
    return UnixHost(
        ip="10.0.0.1",
        element=Element(name="box"),
        creds=[Cred(login="admin", password="pw")],
        log=LogMode.QUIET,
        **kwargs,
    )


def _on_the_stream_fake(host) -> None:
    """Have *host*'s own manager build every session over the fake shell, named ones included."""
    mgr = host._session_mgr
    mgr._session_factory = lambda: DialectSession(DialectShell())
    mgr._named_session_factory = None
    mgr._named_terminal_factory = None


@pytest.mark.asyncio
@pytest.mark.parametrize("build", [_local, _unix], ids=["local", "unix"])
async def test_a_named_session_knows_its_host(build):
    host = build()
    _on_the_stream_fake(host)
    session = await host.open_session("worker")
    try:
        assert session.host is host
    finally:
        await session.close()
        await host.close()


@pytest.mark.asyncio
async def test_the_setup_hook_session_knows_its_host():
    seen: list = []

    async def hook(session, ctx):
        seen.append((ctx.kind, session.host))

    register_session_setup("session-host-hook", hook, overwrite=True)
    try:
        host = _unix(session_setup=SessionSetup(name="session-host-hook"))
        _on_the_stream_fake(host)
        session = await host.open_session("worker")
        await session.close()
        await host.close()
    finally:
        SESSION_SETUPS.unregister(name="session-host-hook")
    assert seen == [("named", host)]


@pytest.mark.asyncio
async def test_a_dry_run_session_knows_its_host():
    host = _unix()
    with active_context(dry_run=True):
        session = await host.open_session("worker")
    assert isinstance(session, DeclinedSession)
    assert session.host is host


@pytest.mark.asyncio
async def test_a_dry_run_session_has_its_host_s_frame():
    """A Zephyr host's declined session has the Zephyr frame, so it reports an unbracketed launch.

    A live session of the host would refuse what its frame refuses; the declined
    one answers the same, instead of the bash frame's bracketed launch.
    """
    host = ZephyrHost(ip="192.0.2.1", element=Element(name="z"), log=LogMode.QUIET)
    with active_context(dry_run=True):
        session = await host.open_session("worker")
    assert isinstance(session, DeclinedSession)
    assert isinstance(session._session._frame, ZephyrFrame)
    assert session._brackets_launch is False


class _CustomHost(LocalHost):
    """A custom host that builds its own manager the way it likes, without ``host=``."""

    @override
    def _rebuild_connections(self) -> None:
        self._session_mgr = session_manager(
            name=self.name,
            log_command=self._log_command,
            log_output=self._log_output,
            fold_log=self._session_fold(),
            session_factory=lambda: DialectSession(DialectShell()),
            command_frame=BashFrame(),
            host_id=self.id,
        )


@pytest.mark.asyncio
async def test_a_custom_host_that_builds_its_own_manager_needs_no_change():
    """The host sets itself on whatever manager it uses: a new one and a rebuilt one alike."""
    host = _CustomHost(log=LogMode.QUIET)
    first = await host.open_session("worker")
    await first.close()
    host._rebuild_connections()
    second = await host.open_session("worker")
    try:
        assert first.host is host
        assert second.host is host
    finally:
        await second.close()
        await host.close()


@pytest.mark.asyncio
async def test_a_session_whose_manager_has_no_host_says_so():
    mgr = session_manager(name="h", session_factory=lambda: DialectSession(DialectShell()))
    session = await mgr.open_session(name="worker")
    try:
        assert isinstance(session, HostSession)
        with pytest.raises(RuntimeError, match="never given a host"):
            _ = session.host
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_the_login_bridge_session_knows_its_host():
    seen: list = []

    async def hook(session, ctx):
        seen.append((ctx.kind, session.host))

    register_session_setup("session-host-bridge", hook, overwrite=True)
    try:
        host = _unix(session_setup=SessionSetup(name="session-host-bridge"))
        await _login_over_a_console(host, _Console(DialectShell()), login_target="admin")
    finally:
        SESSION_SETUPS.unregister(name="session-host-bridge")
    assert seen == [("bridge", host)]


@pytest.mark.asyncio
async def test_a_held_session_keeps_its_host_alive():
    """A caller holding only the session still reaches the host it must close."""
    host = _local()
    _on_the_stream_fake(host)
    session = await host.open_session("worker")
    ref = weakref.ref(host)
    del host
    gc.collect()
    try:
        assert ref() is not None
        assert session.host is ref()
    finally:
        await session.close()
        await session.host.close()
