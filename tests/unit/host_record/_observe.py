"""The internal observer: which session served each call.

What a doubled client cannot see. Each observer wraps one function of the
session manager, calls the real function once with the same arguments,
changes nothing, and notes what it returned as it returns: a session can be
closed again before the call does.
"""

import functools
from collections.abc import Callable
from typing import Any

from ._install import Patch
from ._ledger import Ledger
from ._record import Recorder


def _observer(
    original: Callable[..., Any], note: Callable[[Any, dict[str, Any], Any], None], ledger: Ledger
) -> Callable[..., Any]:
    @functools.wraps(original)
    async def observed(self: Any, *args: Any, **kwargs: Any) -> Any:
        served = await original(self, *args, **kwargs)
        try:
            note(self, kwargs, served)
        except Exception as exc:
            raise ledger.fault("observer", f"{original.__name__}: {exc!r}") from exc
        return served

    return observed


def _parent_entries(recorder: Recorder, ledger: Ledger) -> list[Patch]:
    """Which entry of its parent a container's command took, noted as it is taken.

    The parent's exec (one ``docker exec -i`` line on one of its shells), or a
    channel of the parent's ssh connection whose opening command is the
    container's shell. The parent's exec is noted as it is entered; a channel as
    its open ends, opened or refused, with the opening command it typed.
    """
    from otto.host.host import BaseHost
    from otto.host.session import _DockerSshSession

    def note(**fields: Any) -> None:
        try:
            recorder.note("parent-entry", **fields)
        except Exception as exc:
            raise ledger.fault("observer", f"parent-entry: {exc!r}") from exc

    exec_delegated = BaseHost._exec_delegated
    open_transport = _DockerSshSession.open_transport

    @functools.wraps(exec_delegated)
    async def delegated(self: Any, *args: Any, **kwargs: Any) -> Any:
        note(entry="the parent's exec", parent=type(self).__name__)
        return await exec_delegated(self, *args, **kwargs)

    @functools.wraps(open_transport)
    async def channel(self: Any) -> Any:
        try:
            return await open_transport(self)
        finally:
            note(
                entry="a channel of the parent's ssh connection",
                opening=getattr(self, "_open_cmd", None),
            )

    return [
        Patch(BaseHost, "_exec_delegated", delegated),
        Patch(_DockerSshSession, "open_transport", channel),
    ]


def patches(recorder: Recorder, ledger: Ledger) -> list[Patch]:
    """Observers on the three paths a command takes to its session.

    A note equal to the one before it is not repeated: a command asks for the
    host's own session several times on its way.
    """
    from otto.host.session import SessionManager

    def note(what: str, **fields: Any) -> None:
        before = len(recorder.internal)
        recorder.note(what, **fields)
        if before and recorder.internal[-1] == recorder.internal[before - 1]:
            recorder.internal.pop()

    def default(manager: Any, kwargs: dict[str, Any], session: Any) -> None:
        note(
            "served",
            by="the host's own session",
            terminal=bool(session.reads_a_terminal),
            user=session.current_user,
        )

    def named(manager: Any, kwargs: dict[str, Any], handle: Any) -> None:
        note(
            "opened",
            by="a named session",
            name=kwargs.get("name"),
            as_user=kwargs.get("as_user"),
            terminal=kwargs.get("terminal"),
        )

    def pooled(manager: Any, kwargs: dict[str, Any], handle: Any) -> None:
        note(
            "served",
            by="a pooled session",
            key=manager._pool_key(kwargs.get("user")),
            name=handle.name,
            plain=bool(kwargs.get("plain", False)),
        )

    return [
        *_parent_entries(recorder, ledger),
        Patch(
            SessionManager,
            "_ensure_session",
            _observer(SessionManager._ensure_session, default, ledger),
        ),
        Patch(
            SessionManager, "open_session", _observer(SessionManager.open_session, named, ledger)
        ),
        Patch(
            SessionManager,
            "_acquire_exec_session",
            _observer(SessionManager._acquire_exec_session, pooled, ledger),
        ),
    ]
