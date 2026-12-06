"""The one spelling of a test's session manager and session handles.

A test that builds a :class:`~otto.host.session.SessionManager`, a
:class:`~otto.host.session.HostSession` or a ``_SessionProxyIO`` directly
builds it through these, so a new required construction argument is added
here once. Each supplies the identity fold
(:func:`~otto.host.session.identity_fold`: the handle adds no standing mode)
unless the test passes a ``fold_log`` of its own.
"""

import asyncio
import re
from collections.abc import Callable
from typing import Any

from pydantic import SecretStr
from typing_extensions import override

from otto.host import app_shell as app_shell_mod
from otto.host import session as session_mod
from otto.host.command_frame import BashFrame
from otto.host.host import DEFAULT_COMMAND_TIMEOUT
from otto.host.session import (
    AppReply,
    HostSession,
    SessionManager,
    ShellSession,
    _SessionProxyIO,
    identity_fold,
)
from otto.logger.mode import LogMode
from otto.result import CommandResult
from tests._fixtures.dialect_shell import DialectShell, DialectStreamSession, opened_stream_session
from tests._fixtures.fake_shell import probe_marker
from tests.unit.host._session_feed import identity_handshake_reply, writes_handshake


class Unbracketed(BashFrame):
    """A bash frame that does not bracket an application launch: the bare line is typed."""

    type_name = "unbracketed"
    reads_frame_before_running = False


def session_manager(*args: Any, **kwargs: Any) -> SessionManager:
    """Return ``SessionManager(*args, **kwargs)``, the identity fold unless one is given."""
    kwargs.setdefault("fold_log", identity_fold)
    return SessionManager(*args, **kwargs)


def host_session(*args: Any, **kwargs: Any) -> HostSession:
    """Return ``HostSession(*args, **kwargs)``, the identity fold unless one is given."""
    kwargs.setdefault("fold_log", identity_fold)
    return HostSession(*args, **kwargs)


def proxy_io(*args: Any, **kwargs: Any) -> _SessionProxyIO:
    """Return ``_SessionProxyIO(*args, **kwargs)``, the identity fold unless one is given."""
    kwargs.setdefault("fold_log", identity_fold)
    return _SessionProxyIO(*args, **kwargs)


class RecordingHostSession(HostSession):
    """A real :class:`~otto.host.session.HostSession` that records the AppShell's calls through it.

    ``calls`` holds ``("switch_user", user, n)`` (*n* is how many writes the
    shell had seen when it was asked; the switch is recorded and NOT carried
    out) and ``("close", None)`` (recorded, then carried out). ``expected``
    holds each ``expect`` and each application line (``_app_cmd``, its
    prompt) as ``(pattern, timeout)``, then delegates it;
    ``launches`` holds each ``_launch`` as ``(launch, started, timeout)``, then
    delegates it.
    """

    def __init__(self, *args: Any, shell: DialectShell, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._shell = shell
        self.calls: list[tuple[Any, ...]] = []
        self.expected: list[tuple[re.Pattern[str], float]] = []
        self.launches: list[tuple[str, re.Pattern[str], float]] = []

    @override
    async def switch_user(self, *, user: str = "", password: str | SecretStr | None = None) -> None:
        self.calls.append(("switch_user", user, len(self._shell.writes)))

    @override
    async def close(self) -> None:
        self.calls.append(("close", None))
        await super().close()

    @override
    async def expect(self, pattern: Any, *, timeout: float = DEFAULT_COMMAND_TIMEOUT) -> str:
        self.expected.append((pattern, timeout))
        return await super().expect(pattern, timeout=timeout)

    @override
    async def _app_cmd(
        self,
        text: str,
        *,
        prompt: re.Pattern[str],
        bracketed: bool,
        expects: Any,
        timeout: float,
        log: LogMode,
        ended: Callable[[int], None],
    ) -> AppReply:
        self.expected.append((prompt, timeout))
        return await super()._app_cmd(
            text,
            prompt=prompt,
            bracketed=bracketed,
            expects=expects,
            timeout=timeout,
            log=log,
            ended=ended,
        )

    @override
    async def _launch(
        self, launch: str, *, started: re.Pattern[str], framed: bool, timeout: float
    ) -> CommandResult | None:
        self.launches.append((launch, started, timeout))
        return await super()._launch(launch, started=started, framed=framed, timeout=timeout)


async def app_session(
    shell: DialectShell | None = None,
    *,
    fold_log: Any = identity_fold,
    name: str = "app",
    **session_kw: Any,
) -> tuple[
    RecordingHostSession,
    DialectStreamSession,
    list[tuple[str, LogMode]],
    list[tuple[str, LogMode]],
]:
    """A recording handle over an opened stream session on *shell*, and what it logs.

    Returns the handle, the inner session, the command log and the output log.
    *name* is the handle's session name. The default shell is a mysql-like
    app: launched by ``mysql``, prompting ``mysql> ``, left by ``quit``, and
    ended by a Ctrl+C.
    """
    shell = shell or DialectShell(
        app_launch="mysql\n", app_prompt="mysql> ", app_quit="quit\n", app_dies_on_interrupt=True
    )
    inner = await opened_stream_session(shell, **session_kw)
    commands: list[tuple[str, LogMode]] = []
    outputs: list[tuple[str, LogMode]] = []
    handle = RecordingHostSession(
        name,
        inner,
        lambda text, mode: commands.append((text, mode)),
        lambda text, mode: outputs.append((text, mode)),
        lambda _name: None,
        shell=shell,
        fold_log=fold_log,
    )
    return handle, inner, commands, outputs


def confirms_fail_fast(monkeypatch, *, leave: bool = True) -> None:
    """Shorten the confirm's resend deadline, for a test whose stop must NOT confirm.

    The fake's silent read fails at once, so a confirm that cannot succeed
    spins until its deadline: shortening it only makes that failure come
    sooner. A test whose stop must confirm never calls this: there the
    product's own bounds stand, so a loaded worker cannot run a tiny
    wall-clock bound out before the probe's reply is read. An application
    exit's own deadline, which is also how long the leave waits for the
    application to end after its quit line, is shortened with them unless
    *leave* is false: pass it for a test whose leave must succeed.
    """
    if leave:
        monkeypatch.setattr(app_shell_mod, "_EXIT_RECOVERY_TIMEOUT", 0.01)
    monkeypatch.setattr(session_mod, "_RECOVERY_TIMEOUT", 0.01)
    monkeypatch.setattr(session_mod, "_RECOVERY_PROBE_TIMEOUT", 0.01)


class _StabilityFakeSession(ShellSession):
    """``ShellSession`` that simulates real transport timing.

    ``open_transport()`` and ``close()`` yield to the event loop so concurrent tasks
    can interleave at realistic points. Every command succeeds with
    retcode 0; this module probes the manager, not command flow.
    """

    def __init__(self, instance_id: int) -> None:
        super().__init__()
        self.instance_id = instance_id
        self._read_queue: asyncio.Queue[str] = asyncio.Queue()

    async def open_transport(self) -> None:
        # Yield to mimic real transport setup (TCP+auth in ssh/telnet).
        await asyncio.sleep(0)

    async def write_transport(self, data: str) -> None:
        if writes_handshake(data, self._ready_marker):
            self._read_queue.put_nowait(identity_handshake_reply(self._ready_marker))
        elif self._begin_marker in data:
            self._read_queue.put_nowait(f"{self._begin_marker}\n")
            self._read_queue.put_nowait(f"{self._end_marker_prefix}0__\n")
        elif probe_marker(data) == self._recover_marker:
            # Answer the post-timeout liveness probe (an anchored line ending
            # in ``$?__``, see BashFrame.recover) the way a live shell would —
            # the digits are what prove real execution to ``recover_pattern``.
            # Without this branch every recovery is unsatisfiable and
            # ``confirm_live`` resends until ``_RECOVERY_TIMEOUT`` (5 s)
            # expires, which is how a single fired command budget used to cost
            # 25x this module's whole runtime (issue #359). A fake that answers
            # only the happy protocol does not make timeouts harmless — it
            # makes them maximally expensive, because the error path is where
            # the patient retry budgets live.
            self._read_queue.put_nowait(f"{self._recover_marker}0__\n")

    async def _take_unread(self) -> str:
        return ""

    async def read_transport_until(self, pattern: re.Pattern[str]) -> str:
        buf = ""
        while True:
            chunk = await self._read_queue.get()
            buf += chunk
            if pattern.search(buf):
                return buf

    async def close(self) -> None:
        # Yield to mimic real transport teardown — this is the await point
        # that opens the `_ensure_session()` race window.
        await asyncio.sleep(0)
        self._alive = False
        self._initialized = False


class _Factory:
    """Counting session factory — each call returns a fresh fake."""

    def __init__(self) -> None:
        self.created: list[_StabilityFakeSession] = []

    def __call__(self) -> _StabilityFakeSession:
        session = _StabilityFakeSession(instance_id=len(self.created) + 1)
        self.created.append(session)
        return session

    @property
    def created_count(self) -> int:
        return len(self.created)
