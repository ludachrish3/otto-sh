"""How a contract's command reaches a cell's host: the ENTRY.

A command contract asserts one property of ``host.run`` and ``host.exec``
alike -- two entry points that must agree on the same input (``AGENTS.md``,
"ONE DECISION, ONE PLACE"). So the entry is part of the CELL a contract is
parametrised over, and every command a contract or control issues goes
through :func:`issue`.

WHAT A CONTRACT EXPECTS IS READ OFF THE LAB ENTRY'S FACTS, never off the
host's own resolver. A prediction computed by the code under test agrees with
that code by construction, so it could never go red. :func:`has_terminal`
says whether the session a command is typed into reads a terminal from the
cell's facts; :func:`offers_no_terminal` says whether the host can open one
without a terminal at all -- its family and term, whether it is hooked,
whether its login is proxied.

THE HOOKED-SSH CELL KIND. An ``ssh`` cell whose login is not proxied has two
pooled ``exec`` sessions to check: the one its plain host takes, and the one
that any declared ``session_setup`` hook sends it to, which is set up by the
hook. So :func:`space_for` adds, beside such a cell's ``exec`` leg, a
:attr:`~tests.conformance._resolved.ResolvedCell.hooked` leg, opened through
the venue's ``open_shell_host`` with the marking hook (:data:`HOOK_MARK`): a
cell kind, not an entry, since what is issued is the same ``exec``. Its label
carries the kind's suffix (:data:`~tests.conformance._sample.HOOKED_SUFFIX`).

WHICH CONTRACTS ARE COMMAND CONTRACTS is declared on the contract itself, by
``@pytest.mark.entries("run", "exec")``, and read here by AST
(:func:`entries_declared`) the way ``tests/conformance/_controls.py`` reads
``positive_control`` and ``tests/conformance/_observable.py`` reads
``observable``: the matrix's rows are derived without collecting anything.
:func:`entries_declared` is the ONLY reader of that marker.

A marked contract does not run over the full cell space times its entries:
the entry, not the transfer, is what varies a command, so the space is first
PROJECTED to one cell per ``(element, term)`` (:func:`project`) and then
crossed with the entries the contract declares and the cell admits
(:func:`space_for`). An unmarked contract keeps the full, entry-less space.

A contract may also ask for legs, ``@pytest.mark.legs("proxied")``: a leg is a
further way of reaching a cell that derives from one of its entries (as the
hooked leg derives from ``exec``), so a contract with legs and no entries is
refused (:func:`selection_of`). The entries and legs a contract declares are
one :class:`Selection`, which is what the draw is keyed by.
"""

import ast
import contextlib
import dataclasses
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import AbstractAsyncContextManager
from typing import Any

from otto.host.embedded_host import EmbeddedHost
from otto.host.host import BaseHost, ShellCommand
from otto.host.identity import ROOT_LOGIN
from otto.host.local_host import LocalHost
from otto.result import CommandResult
from tests._fixtures.paths import CHECKOUT_ROOT
from tests._fixtures.session_setup_hooks import temporary_session_setup
from tests.conformance._controls import mark_string_arguments, walk_test_functions
from tests.conformance._framing import clean, clean_labelled
from tests.conformance._resolved import ResolvedCell
from tests.conformance._sample import cell_label

RUN, EXEC = "run", "exec"
"""The two ways a command is issued: ``run`` and ``exec``."""

ENTRIES_MARK = "entries"
"""``@pytest.mark.entries("run", "exec")`` on a command contract."""

ALL_ENTRIES: list[str] = [RUN, EXEC]

LEGS_MARK = "legs"
"""``@pytest.mark.legs("proxied")`` on a command contract."""

PROXIED = "proxied"
"""The leg a cell's proxied login takes, where the cell has a second user to proxy through."""

ALL_LEGS: list[str] = [PROXIED]

UNIX, EMBEDDED, LOCAL_FAMILY = "unix", "embedded", "local"
"""The values :attr:`ResolvedCell.family` takes."""

MARKING_SETUP_HOOK = "conformance-hooked-ssh-mark"
"""The name PREFIX of the one session-setup hook this suite registers (each context
adds a unique suffix). Declaring any hook sends ``exec`` to a pooled session with
a terminal; this one also marks each session it sets up (:data:`HOOK_MARK`), so a
contract can tell a hooked session's state from an unhooked one's."""

HOOK_MARK = "export OTTO_CF_HOOK=ran"
"""What the marking hook runs on each session: the vocabulary's state read prints it."""

_BUSYBOX_ARTIFACT = "busybox-artifact"
_SSH, _CONSOLE = "ssh", "console"


def on_console(resolved: ResolvedCell) -> bool:
    """Whether *resolved*'s cell is on a ``console`` term: the one console discriminator."""
    return resolved.cell.term == _CONSOLE


def _contract_node(contract: str) -> "ast.FunctionDef | ast.AsyncFunctionDef | None":
    """The function *contract* names, parsed off source; ``None`` when this checkout lacks it.

    *contract* is a nodeid (``path::name``, an optional ``[param]`` ignored),
    relative to the checkout. A nodeid whose file is not in this checkout (a
    fabricated contract in a unit test) answers ``None``, so it carries no
    marker.
    """
    base = contract.split("[", 1)[0]
    path = CHECKOUT_ROOT / base.split("::", 1)[0]
    if not path.is_file():
        return None
    return next((node for nodeid, node in walk_test_functions(path) if nodeid == base), None)


def _marked_names(
    node: "ast.FunctionDef | ast.AsyncFunctionDef", mark: str, known: "list[str]"
) -> "list[str]":
    """The arguments of *node*'s ``@pytest.mark.<mark>(...)``, in order; ``[]`` if unmarked.

    A marker naming nothing, or a name not in *known*, raises: a misspelt
    name would otherwise silently drop that part of the contract.
    """
    for decorator in node.decorator_list:
        names = mark_string_arguments(decorator, mark)
        if names is None:
            continue
        unknown = [name for name in names if name not in known]
        if not names or unknown:
            raise ValueError(
                f"{node.name}: @pytest.mark.{mark} must name string literals among "
                f"{known}; unreadable or unknown: {unknown or names}"
            )
        return names
    return []


def entries_declared(contract: str) -> "list[str]":
    """The entries *contract*'s ``@pytest.mark.entries(...)`` names; ``[]`` if unmarked.

    A marker naming an entry this module does not know raises
    (:func:`_marked_names`).
    """
    node = _contract_node(contract)
    return [] if node is None else entries_of_node(node)


def entries_of_node(node: "ast.FunctionDef | ast.AsyncFunctionDef") -> "list[str]":
    """The arguments of *node*'s ``@pytest.mark.entries(...)`` decorator, in order."""
    return _marked_names(node, ENTRIES_MARK, ALL_ENTRIES)


def legs_declared(contract: str) -> "list[str]":
    """The legs *contract*'s ``@pytest.mark.legs(...)`` names; ``[]`` if unmarked.

    Read and refused as :func:`entries_declared` reads entries.
    """
    node = _contract_node(contract)
    return [] if node is None else _marked_names(node, LEGS_MARK, ALL_LEGS)


@dataclasses.dataclass(frozen=True)
class Selection:
    """What a contract selects of a cell: the entries it issues through and the legs it asks for.

    Hashable, so the draw is memoised per selection: two contracts with the
    same selection draw the same cells, and two with different ones never
    share a draw.
    """

    entries: "tuple[str, ...]"
    legs: "tuple[str, ...]"


def selection_of(contract: str) -> Selection:
    """*contract*'s :class:`Selection`, read off its markers.

    Raises:
        ValueError: *contract* asks for legs and declares no entries; a leg
            derives from an entry, so there would be nothing to derive it from.
    """
    selection = Selection(tuple(entries_declared(contract)), tuple(legs_declared(contract)))
    if selection.legs and not selection.entries:
        raise ValueError(
            f"{contract}: @pytest.mark.{LEGS_MARK}{selection.legs} without "
            f"@pytest.mark.{ENTRIES_MARK}: a leg derives from an entry, so declare the "
            f"entries it derives from"
        )
    return selection


#: Why :func:`entries_of` withholds each entry it withholds from some cells, in a
#: reader's words: the command contract pages print it beside the hosts the entry
#: is not checked on (``scripts/render_support_matrix.py``, ``not_checked``). It
#: sits next to the rule so a change to one is a change in front of the other.
ENTRY_REASON = {
    EXEC: (
        "there the applets are put on the `PATH` of the `run` session only, which "
        "a one-off `exec` session never sees"
    ),
}


def entries_of(resolved: ResolvedCell) -> "list[str]":
    """The entries *resolved*'s host can be reached by, in :data:`ALL_ENTRIES` order.

    A BusyBox-artifact cell is ``run`` only: its applets are put on ``PATH``
    inside the ``run`` session, which an ``exec`` session never sees.
    :data:`ENTRY_REASON` says this to a reader.
    """
    if resolved.kind == _BUSYBOX_ARTIFACT:
        return [RUN]
    return [RUN, EXEC]


def offers_no_terminal(resolved: ResolvedCell) -> bool:
    """Whether *resolved*'s host can open a session without a terminal, from the cell's facts.

    The local host: always; every session it opens reads a pipe. A unix host
    over ``ssh``: exactly when its login is not proxied and it is not
    :attr:`~ResolvedCell.hooked`. Any other cell (``telnet``, a console, an
    embedded host) has one mode, a terminal.
    """
    if resolved.family == LOCAL_FAMILY:
        return True
    return (
        resolved.family == UNIX
        and resolved.cell.term == _SSH
        and not resolved.proxied_login
        and not resolved.hooked
    )


def has_terminal(resolved: ResolvedCell) -> bool:
    """Whether the session *resolved*'s entry types a command into reads a terminal.

    From the cell's facts, never from the host's own resolver (the module
    docstring says why). The call here is a user's, with ``terminal`` unset:

    * the local host: never; every session it opens reads a pipe;
    * any other host, ``run`` or ``exec``: always. An unset ``terminal`` is a
      terminal where the host offers one, and every other host offers one.
    """
    return resolved.family != LOCAL_FAMILY


def project(space: "list[ResolvedCell]") -> "list[ResolvedCell]":
    """The first cell of *space* per ``(element, term)``, in *space*'s order."""
    seen: set[tuple[str, str]] = set()
    projected: list[ResolvedCell] = []
    for resolved in space:
        key = (resolved.cell.element, resolved.cell.term)
        if key not in seen:
            seen.add(key)
            projected.append(resolved)
    return projected


def with_entry(resolved: ResolvedCell, entry: str) -> ResolvedCell:
    """*resolved*, reached by *entry*."""
    return dataclasses.replace(resolved, entry=entry)


def hooked_leg(resolved: ResolvedCell) -> "ResolvedCell | None":
    """*resolved*'s ``exec`` leg of the hooked-ssh cell kind, or ``None`` where it has none.

    A cell has one exactly where its venue set ``open_shell_host`` (an ``ssh``
    cell whose login is not proxied); see the module docstring.
    """
    if resolved.open_shell_host is None or EXEC not in entries_of(resolved):
        return None
    return dataclasses.replace(resolved, entry=EXEC, hooked=True)


def leg_of(resolved: ResolvedCell, leg: str) -> "ResolvedCell | None":
    """*resolved*'s *leg*, derived from its entry, or ``None`` where it has none.

    No cell has a :data:`PROXIED` leg yet, so a contract asking for one adds
    nothing to any cell's space.
    """
    if leg not in ALL_LEGS:
        raise ValueError(f"unknown leg {leg!r}; known: {ALL_LEGS}")
    return None


def space_for(contract: str, space: "list[ResolvedCell]") -> "list[ResolvedCell]":
    """The cells *contract* is parametrised over, before the draw.

    Unmarked: *space* itself, entry-less. Marked: :func:`project` of *space*,
    each crossed with the declared entries the cell admits, entry-major
    within a cell, its :func:`hooked_leg` right after its ``exec`` leg and each
    declared leg (:func:`leg_of`) right after the entry it derives from, so
    the order is a pure function of *space* and the :class:`Selection`.
    """
    selection = selection_of(contract)
    if not selection.entries:
        return list(space)
    crossed: "list[ResolvedCell]" = []
    for resolved in project(space):
        for entry in selection.entries:
            if entry not in entries_of(resolved):
                continue
            reached = with_entry(resolved, entry)
            crossed.append(reached)
            leg = hooked_leg(resolved) if entry == EXEC else None
            if leg is not None:
                crossed.append(leg)
            for name in selection.legs:
                derived = leg_of(reached, name)
                if derived is not None:
                    crossed.append(derived)
    return crossed


def opened(resolved: ResolvedCell) -> "AbstractAsyncContextManager[BaseHost]":
    """Open *resolved*'s host the way its kind needs: through the hook for a hooked cell."""
    if resolved.hooked:
        if resolved.open_shell_host is None:
            raise RuntimeError(
                f"{cell_label(resolved)} is a hooked cell but its venue set no open_shell_host"
            )
        return resolved.open_shell_host()
    return resolved.open_host()


async def issue(
    host: BaseHost,
    resolved: ResolvedCell,
    cmd: "str | ShellCommand",
    **kwargs: Any,
) -> CommandResult:
    """Issue *cmd* through *resolved*'s entry; the value carries none of the session's frame.

    The value is judged here, by :func:`~tests.conformance._framing.clean`,
    because a frame that reaches only the value is seen by no log sink.
    """
    if resolved.entry == EXEC:
        result = await host.exec(cmd, **kwargs)
    else:
        result = (await host.run(cmd, **kwargs)).only
    return clean(result, resolved, cmd if isinstance(cmd, str) else cmd.cmd)


async def _mark(session: Any, _ctx: Any) -> None:
    """Run :data:`HOOK_MARK` on the session being set up, through the handle the hook gets."""
    clean_labelled((await session.run(HOOK_MARK)).only, MARKING_SETUP_HOOK, HOOK_MARK)


@contextlib.contextmanager
def marking_session_setup() -> Iterator[str]:
    """Register the marking hook for the life of one hooked host; yield its name.

    :func:`tests._fixtures.session_setup_hooks.temporary_session_setup`, under
    a name of this context's own, so two overlapping hooked hosts never share
    (and never remove) one registry entry.
    """
    with temporary_session_setup(MARKING_SETUP_HOOK, hook=_mark) as name:
        yield name


def hooked(
    build: "Callable[[str], AbstractAsyncContextManager[BaseHost]]",
) -> "Callable[[], AbstractAsyncContextManager[BaseHost]]":
    """Wrap an opener factory *build(session_setup)* into a hooked opener.

    *build* takes the hook name and returns an async context manager over the
    host built with that ``session_setup``; the hook is registered before
    the host is built (construction checks the registry) and unregistered
    after it closes.
    """

    @contextlib.asynccontextmanager
    async def opener() -> AsyncIterator[BaseHost]:
        with marking_session_setup() as hook:
            async with build(hook) as host:
                yield host

    return opener


def family_of(host: BaseHost) -> str:
    """The family *host* was BUILT as, from its class: the venues' one reading of it."""
    if isinstance(host, LocalHost):
        return LOCAL_FAMILY
    if isinstance(host, EmbeddedHost):
        return EMBEDDED
    return UNIX


def _login_cred(entry: "dict[str, Any]", term: str, *, family: str) -> "dict[str, Any] | None":
    """The cred a login over *term* uses, read off *entry*; ``None`` where none applies.

    The first cred with no ``protocols``, or ``protocols`` naming *term*
    (docs/configuration/host-sources.md, "Scoping a cred to a protocol").
    A local or embedded host logs in with no cred, so it answers ``None``
    without reading anything.

    Raises:
        LookupError: *entry* is a unix host's and declares no ``creds``, so
            the fact this reads is missing rather than False.
        ValueError: *family* is none this suite builds.
    """
    if family in (LOCAL_FAMILY, EMBEDDED):
        return None
    if family != UNIX:
        raise ValueError(f"unknown family {family!r}: cannot read its login's cred")
    creds = entry.get("creds")
    if creds is None:
        raise LookupError(f"lab entry {entry.get('name', entry)!r} declares no creds")
    return next((cred for cred in creds if term in cred.get("protocols", [term])), None)


def login_on(entry: "dict[str, Any]", term: str, *, family: str) -> "str | None":
    """The login *entry*'s session over *term* authenticates as; ``None`` where none applies."""
    pick = _login_cred(entry, term, family=family)
    return None if pick is None else pick.get("login")


def password_sudo_on(entry: "dict[str, Any]", term: str, *, family: str) -> bool:
    """Whether *entry*'s login over *term* is one sudo would ask a password of.

    The cred :func:`proxied_on` reads has a ``password`` and its login is not
    root. Whether the device's sudo then asks (no ``NOPASSWD``) is a fact of
    the device, not of the entry, so a venue combines this with what it
    measured.
    """
    pick = _login_cred(entry, term, family=family)
    return pick is not None and bool(pick.get("password")) and pick.get("login") != ROOT_LOGIN


def switch_user_on(entry: "dict[str, Any]", term: str, *, family: str) -> "str | None":
    """A second user *entry*'s login over *term* can become, or ``None``.

    Read off the lab entry, as :func:`proxied_on` reads the login: the first
    cred applying to *term* that is not the login's own, names a login other
    than root and the login's, carries a password and names no ``proxy`` --
    a plain account a session can be opened as, by its own ssh login or by
    ``su`` with that password. A local or embedded host has none.
    """
    login = _login_cred(entry, term, family=family)
    if login is None:
        return None
    for cred in entry.get("creds", []):
        if term not in cred.get("protocols", [term]) or cred is login:
            continue
        name = cred.get("login")
        if name in (ROOT_LOGIN, login.get("login")) or "proxy" in cred:
            continue
        if cred.get("password"):
            return name
    return None


def proxied_on(entry: "dict[str, Any]", term: str, *, family: str) -> bool:
    """Whether *entry*'s creds make a login over *term* a proxied one.

    Read off the LAB ENTRY itself, never through otto's own cred resolver,
    so what a venue expects is independent of the code that picks the
    login: the login over *term* is the first cred that applies to it (no
    ``protocols``, or ``protocols`` naming *term*;
    docs/configuration/host-sources.md, "Scoping a cred to a protocol"), and
    it is proxied when that cred names a ``proxy``.

    A local or embedded host cannot proxy a login, so it answers False
    without reading anything. The cred is :func:`_login_cred`'s, whose
    refusals this raises.
    """
    pick = _login_cred(entry, term, family=family)
    return pick is not None and "proxy" in pick
