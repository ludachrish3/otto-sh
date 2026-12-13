"""The record of every marker id the product mints in this process.

Kept apart from ``_framing.py``, which reads it, so a child process can
install the one recorder (``_login_child.py``) without the suite's own
machinery: it imports only otto's frame module (``otto.host.command_frame``)
and the module holding a marker id's length (``otto.host.shell_liveness``),
with what those two import. What a child imports ahead of otto's own entry
point changes the order otto's modules load in, which is part of what is
tested.
"""

import functools
from collections.abc import Callable
from typing import Any

from otto.host.command_frame import SessionMarkers
from otto.host.shell_liveness import SESSION_ID_LEN

#: The id the product builds a frame from only to measure its length
#: (``otto.host.session``); no command is ever framed with it, and the framing
#: check never counts it.
SIZING_ID = "0" * SESSION_ID_LEN

#: Every id ``SessionMarkers.for_session`` was called with in this process, in
#: call order. A mark is an index into it.
_MINTED: "list[str]" = []

#: Called with each id as it is minted, after it is recorded (:func:`watch_mints`).
_MINT_SINKS: "list[Callable[[str], None]]" = []


def watch_mints(sink: "Callable[[str], None] | None" = None) -> None:
    """Record every id the product mints markers from, leaving what it returns untouched.

    Idempotent, so a second call does not record each mint twice. The wrap
    replaces the classmethod on the class, which every production path
    reaches it through. *sink*, when given, is also called with every id
    minted from now on, after it is recorded: a child process passes one
    that writes the ids where its parent reads them.
    """
    if sink is not None:
        _MINT_SINKS.append(sink)
    if watching():
        return
    product = SessionMarkers.__dict__["for_session"].__func__

    @functools.wraps(product)
    def for_session(cls: Any, *, session_id: str) -> SessionMarkers:
        _MINTED.append(session_id)
        for each in _MINT_SINKS:
            each(session_id)
        return product(cls, session_id=session_id)

    for_session._framing_watch = True  # type: ignore[attr-defined]
    SessionMarkers.for_session = classmethod(for_session)  # type: ignore[method-assign,assignment]


def watching() -> bool:
    """Whether :func:`watch_mints` is installed in this process."""
    return getattr(SessionMarkers.__dict__["for_session"].__func__, "_framing_watch", False)


def mint_mark() -> int:
    """A mark of how many ids were minted so far, for :func:`ids_since`."""
    return len(_MINTED)


def ids_since(mark: int) -> "frozenset[str]":
    """The ids minted after *mark*, without the sizing id."""
    return frozenset(_MINTED[mark:]) - {SIZING_ID}


def ids_before(mark: int) -> "frozenset[str]":
    """The ids minted before *mark* and not again after it, without the sizing id."""
    return frozenset(_MINTED[:mark]) - ids_since(mark) - {SIZING_ID}
