"""The calls: one public verb, the option varied, and how it is made.

:func:`calls_for` assembles them from the ``calls_*`` modules listed in
:data:`CALL_MODULES`.
"""

import contextlib
import contextvars
import importlib
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from .scenarios import Scenario, UserKind

if TYPE_CHECKING:
    from otto.host.host import Host


@dataclass(frozen=True)
class Call:
    """One call of a public verb."""

    id: str
    """Stable; with scenario, variant and backend, the record's key."""
    verb: str
    kind: str | None
    """A :attr:`UserKind.kind`, or ``None``."""
    varied: str
    """``"baseline"``, an option name, or a named combination."""
    reason: str
    """Required for a combination, ``""`` otherwise."""
    run: "Callable[[Host, Scenario, UserKind | None], Awaitable[object]] | None"
    """``None``: the verb has no such option; recorded, never called."""
    history: tuple[str, ...] = ()
    """Ids of calls made first on the same host; ``()`` is a fresh host."""
    secrets: tuple[tuple[str, str], ...] = ()
    """(password the call supplies, a name for it)."""
    setup: bool = False
    """The recipe has setup of its own and places :func:`reached` around the verb under test."""
    per_backend: bool = False
    """The call moves files, so its answer can depend on the transfer backend: it is made
    once per enabled backend of the scenario, each row naming its backend. Every other call
    is made once per scenario, its row's backend ``None``."""
    backends: frozenset[str] | None = None
    """For a per-backend call, the backends it is made with (``None``: every enabled
    backend of the scenario); read only by ``_generate.row_backends``."""
    block: str | None = None
    """The kind of user an enclosing ``as_user()`` is opened as, or ``None``."""
    named_by: str | None = None
    """How the user is named (:data:`NAMED_BY`); ``None``: on the call where it names
    one (:attr:`kind`), else no user is named."""
    named_account: str | None = None
    """The account named where no kind names it (an ``AppShell`` class's ``user``, a
    handle's switch to ``root``)."""
    supplied: str | None = None
    """Where the call hands otto a password (:data:`SUPPLIED_AT`), or ``None``: it hands
    none. Set exactly when :attr:`secrets` is."""
    not_made: str | None = None
    """Why this call has no row on the scenario: listed in its ``not_run``, never made."""


NAMED_BY = ("call", "handle", "app-shell-class", "declared", "none")
"""How a row's user is named: on the call, on a handle's method, by an ``AppShell`` class's
``user``, by the service's declared user, or not at all."""
SUPPLIED_AT = ("call", "handle", "as-user-block")
"""Where a call hands otto a password: on the verb, on a handle's method, to ``as_user()``."""


@dataclass
class Reach:
    """Whether a call's recipe got as far as the verb under test."""

    entered: bool = False


_REACH: contextvars.ContextVar[Reach | None] = contextvars.ContextVar(
    "host_record_reach", default=None
)


@contextlib.contextmanager
def reached() -> Iterator[None]:
    """Mark the verb under test in a recipe that has setup of its own.

    ``async with host.open_session("aux") as s:`` then ``with reached():
    return await s.run(...)``. A recipe with no marker is all the call.
    """
    reach = _REACH.get()
    if reach is not None:
        reach.entered = True
    yield


@contextlib.contextmanager
def watching() -> Iterator[Reach]:
    """Set a fresh :class:`Reach` for one call's recipe; the harness reads it after."""
    reach = Reach()
    token = _REACH.set(reach)
    try:
        yield reach
    finally:
        _REACH.reset(token)


CALL_MODULES: tuple[str, ...] = (
    "calls_command",
    "calls_app_shell",
    "calls_login",
    "calls_transfer",
    "calls_concurrent",
)

ENABLED_BACKENDS: frozenset[str] = frozenset({"scp", "sftp", "ftp", "shell", "nc", "console"})
"""The transfer backends a scenario variant is generated for."""


def recipe_files() -> frozenset[str]:
    """The files a recipe's own code lives in: each module of :data:`CALL_MODULES`, this
    module and the generator that runs them.

    Limit, kept on purpose: a helper a recipe calls in another harness module
    (``scenarios``, ``_outcome``) is not counted. The wider rule (any harness module but
    the ones answering as a server or program) cannot be stated in one sentence: a
    scenario module also holds code that plays the user's own plug-in to otto (the custom
    login proxy in ``scenarios_ssh``), whose deliberate ``LoginProxyError`` is otto's
    answer, not a harness failure.
    """
    names = (*CALL_MODULES, "calls", "_generate")
    return frozenset(
        str(Path(importlib.import_module(f"{__package__}.{name}").__file__ or "").resolve())
        for name in names
    )


def raised_by_recipe(exc: BaseException) -> str | None:
    """Where *exc* was raised, when that is a recipe's own code (``file:line``); else None.

    Decided by the innermost frame of its traceback: an exception raised inside otto, a
    library or a double answering as a server is otto's answer, never a recipe's.
    """
    from ._ledger import HarnessFault

    if isinstance(exc, HarnessFault):
        return None  # already a ledger fault where it was raised: never recorded twice
    tb = exc.__traceback__
    if tb is None:
        return None
    while tb.tb_next is not None:
        tb = tb.tb_next
    name = str(Path(tb.tb_frame.f_code.co_filename).resolve())
    if name not in recipe_files():
        return None
    return f"{Path(name).name}:{tb.tb_lineno}"


def all_calls(scenario: Scenario) -> list[Call]:
    """Every call the modules list for *scenario*, the ones not made included."""
    out: list[Call] = []
    for name in CALL_MODULES:
        out.extend(importlib.import_module(f"{__package__}.{name}").calls(scenario))
    return out


def calls_for(scenario: Scenario) -> list[Call]:
    """Every call made on *scenario*, in the order the modules list them."""
    return [call for call in all_calls(scenario) if call.not_made is None]


KIND_NOT_DECLARED = "the scenario declares no kind of user this call needs"
"""Why a call that needs a kind of user the scenario lacks is not made (its ``not_run``)."""


def not_made(call_id: str, verb: str, why: str) -> Call:
    """A call the recipes would make that this scenario cannot: named with *why*."""
    return Call(call_id, verb, None, "", "", None, not_made=why)
