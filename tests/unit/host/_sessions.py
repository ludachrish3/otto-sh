"""The one spelling of a test's session manager and session handles.

A test that builds a :class:`~otto.host.session.SessionManager`, a
:class:`~otto.host.session.HostSession` or a ``_SessionProxyIO`` directly
builds it through these, so a new required construction argument is added
here once. Each supplies the identity fold
(:func:`~otto.host.session.identity_fold`: the handle adds no standing mode)
unless the test passes a ``fold_log`` of its own.
"""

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
    _SessionProxyIO,
    identity_fold,
)
from otto.logger.mode import LogMode
from otto.result import CommandResult
from tests._fixtures.dialect_shell import DialectShell, DialectStreamSession, opened_stream_session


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
