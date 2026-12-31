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
further way of reaching a cell, taken by each entry the contract declares, or by
the entry-less cell where it declares none (a transfer contract, which keeps every
transfer). And it may ask for ``terminal`` values, ``@pytest.mark.terminals("on",
"off")``, and for the accounts its calls name, ``@pytest.mark.logins("unnamed",
"proxy")``. What a contract declares is one :class:`Selection`, which the draw is
keyed by, and :func:`crossed` is the one expansion of a cell into its variants:
collection, the draw and the list of what is owed all take it.

THE LEGS. The same host, reached through a transformed copy of its lab entry.
On the proxied and chained legs the session logs in as one account and
becomes its own login from there, so every call goes through otto's login
proxy: on the proxied leg the login is one hop away (on the bed, ``test`` by
``su`` from ``vagrant``); on the chained leg it is two (``vagrant``, then
``mysql`` by its declared proxy, then ``test`` by ``su``). Each is the entry's
accounts along one PATH (:func:`leg_entry`). On the own-credential leg the
session is the base cell's own login, and the cell's transfer, which signs in
for itself, signs in as the second user by a credential scoped to it
(:func:`own_credential_entry`). Each venue builds every leg at resolution
through one core (:func:`_built_leg`) with its own opener applying the leg's
transform to the entry it builds from, and carries them on the base cell;
:func:`leg_of` reaches each by an entry. Their facts are read off the
transformed entry by the readers the base cell's are, and the label carries
the leg (:data:`~tests.conformance._sample.PROXIED_SUFFIX`).
"""

import ast
import asyncio
import contextlib
import contextvars
import copy
import dataclasses
import functools
import importlib
import logging
import re
from collections.abc import AsyncIterator, Callable, Iterator, Mapping
from contextlib import AbstractAsyncContextManager
from types import ModuleType
from typing import Any, TypeVar

from otto.host.docker_host import DockerContainerHost
from otto.host.embedded_host import EmbeddedHost
from otto.host.host import BaseHost, ShellCommand
from otto.host.identity import ROOT_LOGIN
from otto.host.local_host import LocalHost
from otto.models.base import Cred, CredSpec
from otto.result import CommandResult
from tests._fixtures.paths import CHECKOUT_ROOT
from tests._fixtures.session_setup_hooks import temporary_session_setup
from tests.conformance._controls import mark_string_arguments, walk_test_functions
from tests.conformance._framing import clean, clean_labelled
from tests.conformance._resolved import (
    OWN_LOGIN,
    PROXY,
    SERVER_REFUSED,
    ProxyUser,
    ResolvedCell,
    SudoFact,
)
from tests.conformance._sample import TERMINAL_WORDS, base_label, cell_label
from tests.conformance._transfer import signs_in_for_itself
from tests.conformance._venue import current_venue

_LOG = logging.getLogger(__name__)

RUN, EXEC = "run", "exec"
"""The two ways a command is issued: ``run`` and ``exec``."""

ENTRIES_MARK = "entries"
"""``@pytest.mark.entries("run", "exec")`` on a command contract."""

ALL_ENTRIES: list[str] = [RUN, EXEC]

LOGIN = "login"
"""A person's interactive ``login`` to the host: an entry a contract may declare.

Outside :data:`ALL_ENTRIES`, which are the ways a command is issued and each
has a command contract page: a ``login`` issues no command of otto's.
:func:`space_for` crosses it with every cell; a contract that declares it
narrows the cells by its own applicable domain."""

SESSION = "session"
"""A command on a named session the item opens (``open_session``)."""

APP_SHELL = "app_shell"
"""A command inside an application shell the item enters."""

DECLARABLE_ENTRIES: "list[str]" = [*ALL_ENTRIES, LOGIN, SESSION, APP_SHELL]
"""Every entry a contract's ``@pytest.mark.entries(...)`` may name, in the published order."""

LEGS_MARK = "legs"
"""``@pytest.mark.legs("proxied")`` on a command contract."""

PROXIED = "proxied"
"""The leg a cell's proxied login takes, where the cell has a second user to proxy through."""

CHAINED = "chained"
"""The leg whose login is two hops deep: through a user the entry declares reachable by a
proxy from the base login, then ``su`` to the proxied leg's login."""

OWN_CREDENTIAL = "own-credential"
"""The leg whose transfer signs in with a credential of its own: the base login's session,
its transfer signed in as the second user by a cred scoped to the transfer's protocol."""

ALL_LEGS: list[str] = [PROXIED, CHAINED, OWN_CREDENTIAL]

PATH_LEGS: list[str] = [PROXIED, CHAINED]
"""The legs whose session walks :attr:`~tests.conformance._resolved.ResolvedCell.hops` to its
login. The own-credential leg has none: its session is the base cell's own."""

TERMINALS_MARK = "terminals"
"""``@pytest.mark.terminals("unset", "off")``: the ``terminal`` values a contract asks for, one
item each. A contract without the mark names no value."""

_TERMINAL_VALUES = {word: value for value, word in TERMINAL_WORDS.items()}

ANOTHER_MODE, REFUSED_VALUE = "another", "refused"
"""Two more words of the mark, each the value a cell's own facts give it, and no item where they
give none (:func:`terminal_values`): the value that gives another mode than leaving it unset
does, and the one the cell's entry refuses."""

_TERMINALS = [*_TERMINAL_VALUES, ANOTHER_MODE, REFUSED_VALUE]
"""Every word the mark takes."""

LANDINGS_MARK = "landings"
"""``@pytest.mark.landings("own", "hooked")``: how the sessions of a contract's items are set
up, one item each. A contract without the mark lands as the host does, and its ``exec`` through
the hook too (:func:`hooked_leg`)."""

OWN_LANDING, HOOKED = "own", "hooked"
"""The host's own landing, and the one through the session-setup hook the venue opens the cell
with (:attr:`~tests.conformance._resolved.ResolvedCell.hooked`)."""

LOGINS_MARK = "logins"
"""``@pytest.mark.logins("unnamed", "proxy")``: the accounts the calls of a contract's items ask
for, one item each (:func:`asked_logins`). A contract without the mark names none."""

UNNAMED, ROOT_ASKED = "unnamed", "root"
"""Two words of the mark beside the ways a target is reached: a call that names no account, and
one that names root, however the cell reaches it."""

ALL_LOGINS: "list[str]" = [UNNAMED, OWN_LOGIN, PROXY, SERVER_REFUSED, ROOT_ASKED]
"""Every word the mark takes, in the order the items are asked."""

SWITCHES_FROM_THE_LOGIN = frozenset({APP_SHELL})
"""The entries that name an account by opening the host's session as its own login and then
switching it (``otto.host.app_shell.AppShell``'s ``user``), so the way to the account starts from
that login. Every other entry reaches a named account by its own chain."""

UNIX, EMBEDDED, LOCAL_FAMILY, CONTAINER = "unix", "embedded", "local", "container"
"""The values :attr:`ResolvedCell.family` takes."""

MARKING_SETUP_HOOK = "conformance-hooked-ssh-mark"
"""The name PREFIX of the one session-setup hook this suite registers (each context
adds a unique suffix). Declaring any hook sends ``exec`` to a pooled session with
a terminal; this one also marks each session it sets up (:data:`HOOK_MARK`), so a
contract can tell a hooked session's state from an unhooked one's."""

HOOK_MARK = "export OTTO_CF_HOOK=ran"
"""What the marking hook runs on each session: the vocabulary's state read prints it."""

_BUSYBOX_ARTIFACT = "busybox-artifact"
_SSH, _TELNET, _CONSOLE = "ssh", "telnet", "console"
_SU = "su"

EntryTransform = Callable[[dict[str, Any]], dict[str, Any]]
"""What an opener applies to a deep copy of the lab entry before it builds the host."""

Opener = Callable[[], AbstractAsyncContextManager[BaseHost]]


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
    return _marked_names(node, ENTRIES_MARK, DECLARABLE_ENTRIES)


def legs_declared(contract: str) -> "list[str]":
    """The legs *contract*'s ``@pytest.mark.legs(...)`` names; ``[]`` if unmarked.

    Read and refused as :func:`entries_declared` reads entries.
    """
    node = _contract_node(contract)
    return [] if node is None else _marked_names(node, LEGS_MARK, ALL_LEGS)


def terminals_declared(contract: str) -> "list[str]":
    """The ``terminal`` values *contract*'s ``@pytest.mark.terminals(...)`` names, as words of
    :data:`~tests.conformance._sample.TERMINAL_WORDS`, or as :data:`ANOTHER_MODE` or
    :data:`REFUSED_VALUE`; ``[]`` if unmarked.

    Read and refused as :func:`entries_declared` reads entries.
    """
    node = _contract_node(contract)
    return [] if node is None else _marked_names(node, TERMINALS_MARK, _TERMINALS)


def landings_declared(contract: str) -> "list[str]":
    """The landings *contract*'s ``@pytest.mark.landings(...)`` names; ``[]`` if unmarked.

    Read and refused as :func:`entries_declared` reads entries.
    """
    node = _contract_node(contract)
    return [] if node is None else _marked_names(node, LANDINGS_MARK, [OWN_LANDING, HOOKED])


def logins_declared(contract: str) -> "list[str]":
    """The logins *contract*'s ``@pytest.mark.logins(...)`` names, words of :data:`ALL_LOGINS`;
    ``[]`` if unmarked.

    Read and refused as :func:`entries_declared` reads entries.
    """
    node = _contract_node(contract)
    return [] if node is None else _marked_names(node, LOGINS_MARK, ALL_LOGINS)


@dataclasses.dataclass(frozen=True)
class Selection:
    """What a contract asks of a cell: the entries it issues through, the legs, the
    ``terminal`` values, the landings and the accounts named, each an item of its own.

    Hashable, so the draw is memoised per selection: two contracts with the
    same selection draw the same cells, and two with different ones never
    share a draw.
    """

    entries: "tuple[str, ...]" = ()
    legs: "tuple[str, ...]" = ()
    terminals: "tuple[str, ...]" = ()
    landings: "tuple[str, ...]" = ()
    logins: "tuple[str, ...]" = ()


def selection_of(contract: str) -> Selection:
    """*contract*'s :class:`Selection`, read off its markers.

    Raises:
        ValueError: *contract* declares entries and asks for the own-credential leg, whose
            transfer alone signs in otherwise: no command goes another way on it.
    """
    selection = Selection(
        entries=tuple(entries_declared(contract)),
        legs=tuple(legs_declared(contract)),
        terminals=tuple(terminals_declared(contract)),
        landings=tuple(landings_declared(contract)),
        logins=tuple(logins_declared(contract)),
    )
    if selection.entries and OWN_CREDENTIAL in selection.legs:
        raise ValueError(
            f"{contract}: @pytest.mark.{LEGS_MARK}({OWN_CREDENTIAL!r}) beside "
            f"@pytest.mark.{ENTRIES_MARK}: only a transfer takes that leg"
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

    The local host: always; every session it opens reads a pipe. A container:
    on its ``exec`` entry only, which runs without a terminal and has no other
    mode; its ``run`` and its sessions have a terminal only. A unix host over
    ``ssh``: exactly when its login is not proxied and it is not
    :attr:`~ResolvedCell.hooked`. Any other cell (``telnet``, a console, an
    embedded host) has one mode, a terminal.
    """
    if resolved.family == LOCAL_FAMILY:
        return True
    if resolved.family == CONTAINER:
        return resolved.entry == EXEC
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
    * a container: on ``run`` (and a session, which is reached as ``run``)
      always, on ``exec`` never; each entry has that one mode;
    * any other host, ``run`` or ``exec``: always. An unset ``terminal`` is a
      terminal where the host offers one, and every other host offers one.
    """
    if resolved.family == CONTAINER:
        return resolved.entry != EXEC
    return resolved.family != LOCAL_FAMILY


def refused_terminal(resolved: ResolvedCell) -> "bool | None":
    """The ``terminal`` value *resolved*'s entry refuses, from the cell's facts; ``None`` if none.

    Only a container refuses one by its entry: each of its entries has one
    mode (:func:`has_terminal`), so the other value is refused. ``run``'s
    value is also a session's, since a session is reached as ``run``.
    """
    if resolved.family != CONTAINER:
        return None
    return not has_terminal(resolved)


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


def hooked_leg(resolved: ResolvedCell, entry: str = EXEC) -> "ResolvedCell | None":
    """*resolved* by *entry* on the hooked-ssh cell kind, or ``None`` where it has none.

    A cell has one exactly where its venue set ``open_shell_host`` (an ``ssh``
    cell whose login is not proxied); see the module docstring.
    """
    if resolved.open_shell_host is None or EXEC not in entries_of(resolved):
        return None
    return dataclasses.replace(resolved, entry=entry, hooked=True)


def leg_of(resolved: ResolvedCell, leg: str) -> "ResolvedCell | None":
    """*resolved*'s *leg*, reached by its entry, or ``None`` where it has none.

    Each leg is built by the venue at resolution (:func:`leg_cell`,
    :func:`own_credential_cell`) and carried on the cell (:data:`PROXIED` as
    ``proxied``, :data:`CHAINED` as ``chained``, :data:`OWN_CREDENTIAL` as
    ``own_credential``); this reaches it by *resolved*'s entry. A hooked cell
    has none: the legs are not combined.
    """
    carried = {
        PROXIED: resolved.proxied,
        CHAINED: resolved.chained,
        OWN_CREDENTIAL: resolved.own_credential,
    }
    assert set(carried) == set(ALL_LEGS), f"leg_of carries {sorted(carried)}, not {ALL_LEGS}"
    if leg not in carried:
        raise ValueError(f"unknown leg {leg!r}; known: {ALL_LEGS}")
    built = carried[leg]
    if built is None or resolved.hooked:
        return None
    return dataclasses.replace(built, entry=resolved.entry)


def proxied_leg(resolved: ResolvedCell) -> "ResolvedCell | None":
    """*resolved*'s :data:`PROXIED` leg (:func:`leg_of`)."""
    return leg_of(resolved, PROXIED)


def leg_entry(entry: "dict[str, Any]", *, path: "tuple[str, ...]", term: str) -> "dict[str, Any]":
    """A copy of *entry* whose session logs in as ``path[0]`` and ends up as ``path[-1]``,
    passing through each account between them in order: THE ONE TRANSFORM of both legs.

    Each account's cred is its cred over *term* (:func:`cred_of`). The last account's
    cred first, carrying ``proxy: "su"`` and ``via`` the
    account before it; then each middle account's cred, as the entry
    declares it, last hop first (each must already name a proxy whose
    ``via`` is the account before it); then the first account's own cred;
    every other cred after them in the entry's order. A host logs in as the
    first cred that applies to its term, and a cred with a proxy is reached
    through its ``via`` (``otto.host.login_proxy``, ``resolve_chain``), so the
    session walks *path*. *entry* itself is not changed.

    Raises:
        ValueError: *path* has fewer than two accounts; *entry* holds no cred
            for one of them; the first names a proxy (it is logged in to
            directly); or a middle one is not declared reachable from the
            account before it.
    """
    creds = entry.get("creds", [])
    if len(path) < 2:
        raise ValueError(
            f"lab entry {entry.get('name', '?')!r}: a leg path {path} needs a start and an end"
        )
    found = [cred_of(creds, hop, term) for hop in path]
    first, middles, last = found[0], found[1:-1], found[-1]
    declared = all(
        cred is not None and "proxy" in cred and proxy_via(cred, path[0]) == before
        for cred, before in zip(middles, path[:-2], strict=True)
    )
    if first is None or "proxy" in first or last is None or not declared:
        raise ValueError(
            f"lab entry {entry.get('name', '?')!r} cannot reach {path[-1]!r} along {path}: "
            f"its creds name {[(cred.get('login'), cred.get('via')) for cred in creds]}"
        )
    walked = [last, *reversed(middles), first]
    rest = [cred for cred in creds if all(cred is not taken for taken in walked)]
    transformed = copy.deepcopy(entry)
    transformed["creds"] = copy.deepcopy(
        [{**last, "proxy": _SU, "via": path[-2]}, *reversed(middles), first, *rest]
    )
    return transformed


def proxy_via(cred: "dict[str, Any]", login: str) -> str:
    """The account *cred*'s proxy is typed from: its ``via``, else *login*, the account the
    session logged in as. THE ONE READING of a proxy cred's ``via``."""
    return cred.get("via", login)


def is_leg(resolved: ResolvedCell) -> bool:
    """Whether *resolved* is any leg (:data:`ALL_LEGS`), not the cell its venue resolved."""
    return bool(resolved.leg)


def chain_middle(entry: "dict[str, Any]", term: str, *, family: str) -> "str | None":
    """The account the :data:`CHAINED` leg passes through: the first user *entry* declares
    reachable over *term* by a proxy typed from its login (:func:`proxy_users_on`), or
    ``None`` where it declares none."""
    login = login_on(entry, term, family=family)
    return next(
        (proxy.login for proxy in proxy_users_on(entry, term, family=family) if proxy.via == login),
        None,
    )


def leg_cell(
    base: ResolvedCell,
    entry: "dict[str, Any]",
    *,
    leg: str,
    login: "str | None",
    middle: "tuple[str, ...]" = (),
    open_host_for: "Callable[[EntryTransform], Opener]",
    sudo: "Mapping[tuple[str, str], SudoFact]",
    stand_in: bool = False,
) -> "ResolvedCell | None":
    """*base*'s *leg*: its session logs in as *base*'s login, passes through each account of
    *middle*, and becomes *login* by ``su``. The builder of both path legs, over the one
    core every leg goes through (:func:`_built_leg`).

    *entry* is the lab entry *base*'s opener builds its host from; *login* the
    account the leg's session ends up as (``None``: no leg); *middle* the
    accounts between (empty for :data:`PROXIED`, the entry's proxy user for
    :data:`CHAINED`); *open_host_for* the venue's opener, given the transform
    it applies to the entry; *sudo* the venue's
    :class:`~tests.conformance._resolved.SudoFact` per ``(element, login)``.
    *stand_in* says *login* is the hermetic stand-in, which ``su`` reaches
    without a password; any other *login* must carry a password for ``su`` to
    be answered.

    ``None`` unless *base* is a unix cell over ``ssh`` or ``telnet`` (a
    console cell is left out: see ``tests/conformance/_bed.py``,
    ``BED_SUDO``) whose login is not proxied, *login* has a cred that ``su``
    can be answered for, and *sudo* has a row for the leg's login and for its
    second user: a missing row gives no leg rather than a guessed fact. Nor is
    there a leg where the transformed entry's chain does not resolve hop by hop
    (each ``via`` with a cred of the same scope or an unscoped one), as the
    product refuses it.

    Raises:
        RuntimeError: the transformed entry's second user is its login, which
            would make every user arm vacuous.
        ValueError: the transformed entry's login over the cell's term is not
            *login* (its cred is scoped to another term), so the leg would
            measure an account nobody asked for.
    """
    if login is None or not _takes_a_leg(base):
        return None
    via = login_on(entry, base.cell.term, family=base.family)
    target = cred_of(entry.get("creds", []), login, base.cell.term)
    if via is None or target is None or not (stand_in or target.get("password")):
        return None
    path = (via, *middle, login)
    try:
        walked = leg_entry(entry, path=path, term=base.cell.term)
    except ValueError:
        # An entry the transform cannot walk over this term gives no leg, as a missing
        # cred does: one lab entry never breaks collection.
        return None
    if _chain_of(walked.get("creds", []), login, base.cell.term) != path:
        # The product refuses a hop whose ``via`` has no cred of the same scope or an
        # unscoped one, so a transformed chain that does not resolve gives no leg.
        return None

    def transform(declared: "dict[str, Any]") -> "dict[str, Any]":
        return leg_entry(declared, path=path, term=base.cell.term)

    return _built_leg(
        base,
        entry,
        leg=leg,
        transform=transform,
        hops=path[:-1],
        login=login,
        open_host_for=open_host_for,
        sudo=sudo,
        stand_in=stand_in,
    )


def _takes_a_leg(base: ResolvedCell) -> bool:
    """Whether *base* is a cell a leg is built from: a unix cell over ``ssh`` or ``telnet``
    (a console cell is left out: see ``tests/conformance/_bed.py``, ``BED_SUDO``) whose
    login is direct and which is not hooked."""
    return (
        base.family == UNIX
        and base.cell.term in (_SSH, _TELNET)
        and not base.proxied_login
        and not base.hooked
    )


def own_credential_entry(
    entry: "dict[str, Any]", *, account: str, protocol: str
) -> "dict[str, Any]":
    """A copy of *entry* with *account*'s cred, scoped to *protocol*, placed first: THE ONE
    TRANSFORM of the own-credential leg.

    A cred scoped to a protocol wins that protocol's default pick and applies to
    no other (``otto.host.login_proxy.default_login``), so *protocol* signs in as
    *account* while the session over the cell's term logs in as before.
    *entry* itself is not changed.

    The cred copied is *account*'s over *protocol* (:func:`cred_of`), which must be
    direct (no proxy) and carry a password.

    Raises:
        ValueError: *entry* already scopes a cred of *account* to *protocol*, or
            holds no direct cred of *account* that applies to it with a
            password.
    """
    name = entry.get("name", "?")
    dicts = entry.get("creds", [])
    if any(d.get("login") == account and protocol in d.get("protocols", []) for d in dicts):
        raise ValueError(
            f"lab entry {name!r} already scopes a cred of {account!r} to {protocol}: the "
            f"own-credential leg would measure the entry as it is"
        )
    declared = cred_of(dicts, account, protocol)
    if declared is None or not declared.get("password") or "proxy" in declared:
        raise ValueError(
            f"lab entry {name!r} declares no direct cred of {account!r} that applies to "
            f"{protocol} and carries a password to sign in with"
        )
    transformed = copy.deepcopy(entry)
    scoped = {"login": account, "password": declared["password"], "protocols": [protocol]}
    transformed["creds"] = [scoped, *copy.deepcopy(entry["creds"])]
    return transformed


def own_credential_cell(
    base: ResolvedCell,
    entry: "dict[str, Any]",
    *,
    open_host_for: "Callable[[EntryTransform], Opener]",
    sudo: "Mapping[tuple[str, str], SudoFact]",
) -> "ResolvedCell | None":
    """*base*'s :data:`OWN_CREDENTIAL` leg: the same login, its transfer signed in as
    *base*'s second user by a cred scoped to the transfer (:func:`own_credential_entry`).

    ``None`` unless *base* takes a leg (as :func:`leg_cell`'s legs do), its
    transfer signs in for itself
    (:func:`~tests.conformance._transfer.signs_in_for_itself`), it has a second
    user, and *entry* is one the transform takes (that user not already scoped to the
    transfer, with a direct cred and a password that applies to it), as :func:`leg_cell`
    gives no leg for an entry it cannot walk: one lab entry never breaks collection.
    """
    account, transfer = base.switch_user, base.cell.transfer
    if account is None or not _takes_a_leg(base) or not signs_in_for_itself(transfer):
        return None
    try:
        own_credential_entry(entry, account=account, protocol=transfer)
    except ValueError:
        return None

    def transform(declared: "dict[str, Any]") -> "dict[str, Any]":
        return own_credential_entry(declared, account=account, protocol=transfer)

    return _built_leg(
        base,
        entry,
        leg=OWN_CREDENTIAL,
        transform=transform,
        hops=(),
        login=base.login,
        open_host_for=open_host_for,
        sudo=sudo,
    )


def transfer_login_on(entry: "dict[str, Any]", transfer: str) -> "str | None":
    """The account *entry*'s *transfer* signs in as, where it signs in for itself, read off
    the entry by this suite, never by the product's resolver it checks: the first cred that
    applies to *transfer* (:func:`applies_to`), then the end of its chain that is logged in
    to directly (each proxied cred's ``via``, else the first direct cred that applies),
    which is what a transfer with no shell to replay hops on authenticates as. ``None`` for
    a transfer that rides the session or its ssh connection, or where no cred applies."""
    if not signs_in_for_itself(transfer):
        return None
    creds = entry.get("creds", [])
    first = next((cred for cred in creds if applies_to(cred, transfer)), None)
    cred = None if first is None else cred_of(creds, first.get("login"), transfer)
    seen: "set[int]" = set()
    while cred is not None and "proxy" in cred and id(cred) not in seen:
        seen.add(id(cred))
        cred = _via_of(creds, cred, transfer)
    return None if cred is None or "proxy" in cred else cred.get("login")


def cred_of(creds: "list[dict[str, Any]]", login: "str | None", protocol: str) -> "dict | None":
    """*login*'s cred over *protocol* among *creds*: one scoped to *protocol* wins over an
    unscoped one, and one scoped elsewhere is never it. THE ONE PRECEDENCE this suite reads a
    scoped cred by, written from the documented rule, never through the product's lookup."""
    mine = [cred for cred in creds if cred.get("login") == login]
    scoped = next((cred for cred in mine if protocol in (cred.get("protocols") or [])), None)
    return scoped or next((cred for cred in mine if not cred.get("protocols")), None)


def _walk_of(
    creds: "list[dict[str, Any]]", login: str, protocol: str
) -> "list[dict[str, Any]] | None":
    """The creds a session over *protocol* passes through to become *login*, first the one
    logged in to directly, each hop resolved by :func:`_via_of`; ``None`` where a hop does
    not resolve or the chain loops. THE ONE WALK of a login's proxies."""
    cred = cred_of(creds, login, protocol)
    walked: "list[dict[str, Any]]" = []
    seen: "set[int]" = set()
    while cred is not None and id(cred) not in seen:
        seen.add(id(cred))
        walked.append(cred)
        if "proxy" not in cred:
            return walked[::-1]
        cred = _via_of(creds, cred, protocol)
    return None


def _chain_of(creds: "list[dict[str, Any]]", login: str, protocol: str) -> "tuple[str, ...] | None":
    """The accounts of :func:`_walk_of`, in its order; ``None`` where it does not resolve."""
    walked = _walk_of(creds, login, protocol)
    return None if walked is None else tuple(cred["login"] for cred in walked)


def login_chain(entry: "dict[str, Any]", login: str, protocol: str) -> "tuple[str, ...] | None":
    """How a session over *protocol* on *entry*'s host becomes *login*, as a route states it:
    the account logged in to directly, then ``<proxy>:<account>`` for each hop after it.
    ``None`` where the chain does not resolve, and the product refuses the login.
    """
    walked = _walk_of(entry.get("creds", []), login, protocol)
    if walked is None:
        return None
    first, *hops = walked
    return (first["login"], *(f"{hop['proxy']}:{hop['login']}" for hop in hops))


def declared_chains(entry: "dict[str, Any]", protocol: str) -> "dict[str, tuple[str, ...] | None]":
    """The :func:`login_chain` of each account *entry* declares that applies to *protocol*."""
    logins = [c["login"] for c in entry.get("creds", []) if c.get("login")]
    return {
        login: login_chain(entry, login, protocol)
        for login in dict.fromkeys(logins)
        if cred_of(entry["creds"], login, protocol) is not None
    }


def switches_from(
    entry: "dict[str, Any]", login: str, protocol: str
) -> "dict[str, tuple[str, ...]]":
    """How a session open on *entry*'s host as *login* becomes each other account *entry* declares
    that applies to *protocol* (:func:`_switches_to`)."""
    return {
        user: _switches_to(entry, user, protocol, login)
        for user in declared_chains(entry, protocol)
        if user != login
    }


def _switches_to(
    entry: "dict[str, Any]",
    user: str,
    protocol: str,
    current: str,
    towards: "tuple[str, ...]" = (),
) -> "tuple[str, ...]":
    """``<proxy>:<account>`` for each switch that takes *current*'s shell to *user*, in order. An
    account whose cred names a ``via`` is switched to from that one, which is switched to first
    where it is not *current*; any other from *current*. A cred with no proxy is by ``su``.
    *towards* are the accounts being switched to by way of *user*.

    Raises:
        ValueError: a ``via`` leads back to an account it is on the way to, or to one *entry*
            declares no cred of for *protocol*.
    """
    way = (*towards, user)
    cred = cred_of(entry["creds"], user, protocol)
    if user in towards or cred is None:
        why = "comes back to itself" if user in towards else f"has no cred over {protocol}"
        raise ValueError(f"the way to {way[0]!r} from {current!r} by {way} {why}")
    via = cred.get("via")
    first = () if via in (None, current) else _switches_to(entry, via, protocol, current, way)
    return (*first, f"{cred.get('proxy', _SU)}:{user}")


def _via_of(
    creds: "list[dict[str, Any]]", cred: "dict[str, Any]", protocol: str
) -> "dict[str, Any] | None":
    """The cred a proxied *cred* is reached through: its ``via``'s cred of the same scope,
    else that account's unscoped one; with no ``via``, the first direct cred scoped to
    *protocol*, else the first direct unscoped one."""
    via = cred.get("via")
    if via:
        scope = sorted(cred.get("protocols") or [])
        mine = [other for other in creds if other.get("login") == via]
        same = next((o for o in mine if sorted(o.get("protocols") or []) == scope), None)
        return same or next((o for o in mine if not o.get("protocols")), None)
    direct = [other for other in creds if "proxy" not in other]
    scoped = next((o for o in direct if protocol in (o.get("protocols") or [])), None)
    return scoped or next((o for o in direct if not o.get("protocols")), None)


def _built_leg(
    base: ResolvedCell,
    entry: "dict[str, Any]",
    *,
    leg: str,
    transform: "EntryTransform",
    hops: "tuple[str, ...]",
    login: "str | None",
    open_host_for: "Callable[[EntryTransform], Opener]",
    sudo: "Mapping[tuple[str, str], SudoFact]",
    stand_in: bool = False,
) -> "ResolvedCell | None":
    """*base*'s *leg*, its host built from the entry *transform* returns: THE ONE CORE every
    leg goes through, the transform its sanctioned variation.

    Every fact of the leg is read off the TRANSFORMED entry by the readers the
    base cell's facts come from (:func:`login_on`, :func:`proxied_on`,
    :func:`switch_user_on`, :func:`password_sudo_on`, :func:`proxy_users_on`,
    :func:`server_refused_users_on`, :func:`transfer_login_on`); nothing the entry answers is
    copied from *base*.
    ``None`` where *sudo* has no row the leg's facts need.

    Raises:
        RuntimeError: the transformed entry's second user is its login.
        ValueError: the transformed entry's login over the cell's term is not
            *login*.
    """
    term, family, element = base.cell.term, base.family, base.cell.element
    transformed = transform(entry)
    leg_login = login_on(transformed, term, family=family)
    switch_user = switch_user_on(transformed, term, family=family)
    if leg_login != login:
        raise ValueError(
            f"{element}: the leg was to log in as {login!r} over {term}, but its entry's "
            f"login there is {leg_login!r} (a cred scoped to another term?)"
        )
    facts = cell_sudo(
        sudo,
        element,
        login=leg_login,
        switch_user=switch_user,
        asked=password_sudo_on(transformed, term, family=family),
    )
    if facts is None:
        return None
    if switch_user == leg_login:
        raise RuntimeError(f"{element}: the leg's second user {switch_user!r} is its login")
    built = dataclasses.replace(
        base,
        open_host=open_host_for(transform),
        entry="",
        leg=leg,
        hops=hops,
        transfer_login=transfer_login_on(transformed, base.cell.transfer),
        proxied=None,
        chained=None,
        own_credential=None,
        hooked=False,
        open_shell_host=None,
        proxied_login=proxied_on(transformed, term, family=family),
        password_sudo=facts.password_sudo,
        switch_user=switch_user,
        switch_user_direct=switch_user is not None,
        switch_user_stand_in=False,
        switch_user_sudo=facts.switch_user_sudo,
        proxy_users=proxy_users_on(transformed, term, family=family),
        server_refused_users=server_refused_users_on(transformed, term, family=family),
        login_stand_in=stand_in,
        login=leg_login,
        login_sudo=facts.login_sudo,
    )
    return _with_leg_route(built, transformed)


def _with_leg_route(built: ResolvedCell, transformed: "dict[str, Any]") -> ResolvedCell:
    """*built*, a leg, its route's accounts read off *transformed*, the entry its host is built
    from. A base cell that states no route gives its legs none."""
    if built.route_facts is None:
        return built
    return dataclasses.replace(
        built,
        route_facts=dataclasses.replace(
            built.route_facts,
            login_chain=None
            if built.login is None
            else login_chain(transformed, built.login, built.cell.term),
            switches={}
            if built.login is None
            else switches_from(transformed, built.login, built.cell.term),
            transfer_login=built.transfer_login,
        ),
    )


@dataclasses.dataclass(frozen=True)
class CellSudo:
    """A cell's sudo facts, as :func:`cell_sudo` reads them off a venue's table."""

    password_sudo: bool
    """:attr:`~tests.conformance._resolved.ResolvedCell.password_sudo`."""

    switch_user_sudo: "SudoFact | None"
    """:attr:`~tests.conformance._resolved.ResolvedCell.switch_user_sudo`: the second
    user's whole fact, ``None`` where the cell has no second user."""

    login_sudo: "SudoFact | None"
    """:attr:`~tests.conformance._resolved.ResolvedCell.login_sudo`."""


def cell_sudo(
    sudo: "Mapping[tuple[str, str], SudoFact]",
    element: str,
    *,
    login: "str | None",
    switch_user: "str | None",
    asked: bool,
) -> "CellSudo | None":
    """The sudo facts of a cell on *element* whose session is *login*, from the *sudo* table.

    The one reader of a venue's table, for a base cell and for a leg alike.
    *switch_user* is the cell's second user, or None; *asked* says the login
    is one sudo would ask a password of (:func:`password_sudo_on`), which the
    device's row then confirms or not.

    None when a fact the cell needs has no row: a login that is neither root
    nor absent, or a second user. A login with no row is unknown, never a
    guessed default; root and a login-less host need none.
    """
    own = sudo.get((element, login)) if login is not None else None
    if own is None and login is not None and login != ROOT_LOGIN:
        return None
    other = sudo.get((element, switch_user)) if switch_user is not None else None
    if switch_user is not None and other is None:
        return None
    return CellSudo(
        password_sudo=asked and own is not None and own.may_sudo and own.asks_password,
        switch_user_sudo=other,
        login_sudo=own,
    )


def space_for(
    contract: str, space: "list[ResolvedCell]", *, venue: "str | None" = None
) -> "list[ResolvedCell]":
    """The cells *contract* is parametrised over in *venue* (the run's), before the draw.

    Unmarked: *space* itself. Marked: :func:`selected_cells` by its markers and by its
    :func:`space_draw`, so the order is a pure function of *space* and of the contract.
    """
    selection = selection_of(contract)
    if selection == Selection():
        return list(space)
    own = space_draw(contract)
    kept = None if own is None else own(space, venue or current_venue())
    return selected_cells(space, selection, kept)


def draw_words(contract: str) -> str:
    """What the log names *contract*'s draw by, after the venue: each kind of its selection and
    its :func:`space_draw`, or nothing where it takes the run's own draw. Two contracts have
    the same words exactly where they take the same draw."""
    selection = selection_of(contract)
    if selection == Selection():
        return ""
    words = [
        f" {field.name}={','.join(getattr(selection, field.name))}"
        for field in dataclasses.fields(selection)
        if getattr(selection, field.name)
    ]
    own = space_draw(contract)
    if own is not None:
        words.append(f" draw={own.__module__.rpartition('.')[2]}.{own.__name__}")
    return "".join(words)


def module_of(contract: str) -> ModuleType:
    """The module *contract* is in, imported: its rule and its draw live there."""
    path = contract.partition("::")[0]
    return importlib.import_module(path.removesuffix(".py").replace("/", "."))


def space_draw(contract: str) -> "ModuleDraw | None":
    """The draw *contract*'s space is narrowed by before the run's own draw, or ``None``.

    Its module's (:func:`module_draw`), where the contract declares entries: there it stands in
    for the one cell per element and term (:func:`project`). Any other contract keeps every
    transfer, and its module's rule leaves out what its draw does, so that a key the rule does
    not ask is still seen and written down as an exclusion.
    """
    return module_draw(contract) if selection_of(contract).entries else None


ModuleDraw = Callable[[list[ResolvedCell], str], frozenset[str]]
"""A module's draw (``drawn``): the labels it keeps of a venue's space."""


def module_draw(contract: str) -> "ModuleDraw | None":
    """The draw (``drawn``) *contract*'s module declares, or ``None``: THE ONE READING of it.

    The module is imported only where its source names one, so asking for the cells of any
    other contract costs a read.
    """
    return module_of(contract).drawn if _names_a_draw(contract.partition("::")[0]) else None


@functools.cache
def _names_a_draw(module: str) -> bool:
    path = CHECKOUT_ROOT / module
    return path.is_file() and bool(
        re.search(r"^(def drawn\(|drawn = )", path.read_text(), re.MULTILINE)
    )


def selected_cells(
    space: "list[ResolvedCell]", selection: Selection, kept: "frozenset[str] | None" = None
) -> "list[ResolvedCell]":
    """The cells of *space* a contract with *selection* measures: its base cells, chosen first,
    each in every variant (:func:`crossed`).

    THE ONE CHOICE of the base cells: those a module's own draw *kept*, by their labels; else
    one per element and term where the contract declares entries, whose answers do not depend
    on the transfer (:func:`project`); else all.
    """
    if kept is not None:
        return crossed([cell for cell in space if base_label(cell) in kept], selection)
    return crossed(project(space) if selection.entries else space, selection)


def crossed(space: "list[ResolvedCell]", selection: Selection) -> "list[ResolvedCell]":
    """Each cell of *space* in every variant *selection* asks for: THE ONE EXPANSION.

    Entry-major within a cell: each account it asks for (:func:`asked_logins`), its
    :func:`hooked_leg` right after its ``exec``, each declared
    leg right after the entry it is reached by, and each of those once per ``terminal`` value.
    A selection with no entry expands the entry-less cell. Every cell of *space* is kept,
    whatever its transfer (:func:`selected_cells` projects first).

    An entry outside :data:`ALL_ENTRIES` is crossed with every cell, whether or not otto has
    it for that host (an embedded board has no ``login`` yet), and so is each ``terminal``
    value named outright (:func:`terminal_values`): the contract's applicable domain says
    which it is about. A contract that lands through the hook alone is asked of the plain
    cell where there is no hook to open it by, for the same reason.
    """
    return [
        reached if value is None else dataclasses.replace(reached, terminal=value)
        for resolved in space
        for reached in _reached(resolved, selection)
        for value in terminal_values(reached, selection.terminals)
    ]


def terminal_values(reached: ResolvedCell, words: "tuple[str, ...]") -> "list[bool | None]":
    """The ``terminal`` values *words* name on *reached*, in order; unset alone for no word."""
    values: "list[bool | None]" = []
    for word in words or (TERMINAL_WORDS[None],):
        if word == ANOTHER_MODE:
            values += [False] if has_terminal(reached) and offers_no_terminal(reached) else []
        elif word == REFUSED_VALUE:
            refused = refused_terminal(reached)
            values += [] if refused is None else [refused]
        else:
            values.append(_TERMINAL_VALUES[word])
    return values


def asked_logins(resolved: ResolvedCell, words: "tuple[str, ...]") -> "list[str | None]":
    """The accounts *words* name on *resolved*, in order and each once, ``None`` for a call that
    names none; no word is that call alone: THE ONE EXPANSION of requested logins.

    Each account is one the cell's facts give (:attr:`~ResolvedCell.targets`), and root where
    the cell has a login that is not root. Whether the host lets it in is no matter here: a
    refused one is owed its refusal.
    """
    asked: "list[str | None]" = []
    for word in words or (UNNAMED,):
        if word == UNNAMED:
            asked.append(None)
        elif word == ROOT_ASKED:
            asked += [] if resolved.login in (None, ROOT_LOGIN) else [ROOT_LOGIN]
        else:
            asked += [target.user for target in resolved.targets if target.reached_by == word]
    return list(dict.fromkeys(asked))


def _reached(resolved: ResolvedCell, selection: Selection) -> "Iterator[ResolvedCell]":
    """*resolved* by each entry, login and leg of *selection*, in :func:`crossed`'s order.

    A named account is asked of the cell as its host lands, and of a leg where the entry
    switches to it from the session's own login (:data:`SWITCHES_FROM_THE_LOGIN`), which a leg
    changes. By any other entry a call that names an account walks that one's own chain, on a
    leg as on the cell.
    """
    for entry in selection.entries or ("",):
        if entry in ALL_ENTRIES and entry not in entries_of(resolved):
            continue
        by_entry = with_entry(resolved, entry)
        landings = selection.landings or (OWN_LANDING, *([HOOKED] if entry == EXEC else []))
        hooked = hooked_leg(resolved, entry) if HOOKED in landings else None
        if OWN_LANDING in landings or hooked is None:
            for user in asked_logins(resolved, selection.logins):
                yield dataclasses.replace(by_entry, asked_login=user)
        if hooked is not None:
            yield hooked
        for name in selection.legs:
            leg = leg_of(by_entry, name)
            if leg is None:
                continue
            switched = entry in SWITCHES_FROM_THE_LOGIN
            for user in asked_logins(leg, selection.logins) if switched else (None,):
                yield dataclasses.replace(leg, asked_login=user)


_Opened = TypeVar("_Opened")


@contextlib.asynccontextmanager
async def closed_beside(
    opening: "AbstractAsyncContextManager[_Opened]",
    label: str,
    *,
    declared: "type[BaseException] | None" = None,
) -> AsyncIterator[_Opened]:
    """*opening*, a host's own, where a fault closing it is reported beside what the body raised
    and never instead of it: THE ONE TEARDOWN RULE of the identity contracts' hosts.

    The body's error keeps propagating, the same object, and the fault is logged; where the
    body passed, the fault is the failure. A cancellation goes before any other error,
    whichever of the two it is, and the first of two before the second. Where the body's error
    is a *declared* one, an expected failure, it is raised joined with the fault as a plain
    AssertionError, so the expected failure never absorbs the fault. A fault that is neither an
    error nor a cancellation (an interrupt, an exit, an outcome of pytest's) ends the run
    whatever the body raised.
    """
    body: "BaseException | None" = None
    try:
        async with opening as host:
            try:
                yield host
            except BaseException as failed:
                body = failed
                raise
    except BaseException as closing:
        if body is None or closing is body:
            raise
        _LOG.error("%s: closing the host failed beside %r: %r", label, body, closing)
        if not isinstance(closing, (Exception, asyncio.CancelledError)):
            raise
        if isinstance(body, Exception) and not isinstance(closing, Exception):
            raise
        if declared is not None and isinstance(body, declared):
            joined = AssertionError(f"{body}\nand closing the host failed: {closing!r}")
            raise joined from closing
    if body is not None:
        # Raised out of the handler: in it, the fault would become the error's own context.
        raise body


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
    result = await issued(host, resolved.entry, cmd, **kwargs)
    return clean(result, resolved, cmd if isinstance(cmd, str) else cmd.cmd)


async def issued(
    host: BaseHost, entry: str, cmd: "str | ShellCommand", **kwargs: Any
) -> CommandResult:
    """*cmd*'s value through *entry*, ``exec`` or ``run``, unjudged: its caller judges it.

    A :data:`SESSION` or :data:`APP_SHELL` item has a handle of its own to send through, so a
    call of the host's own from one would be evidence for a route nobody asked.
    """
    if entry in (SESSION, APP_SHELL):
        raise ValueError(f"an item on the {entry!r} entry sends through its own handle, not here")
    if entry == EXEC:
        return await host.exec(cmd, **kwargs)  # value judged by issue or the answer judges
    return (await host.run(cmd, **kwargs)).only  # value judged by issue or the answer judges


async def _mark(session: Any, _ctx: Any) -> None:
    """Run :data:`HOOK_MARK` on the session being set up, through the handle the hook gets."""
    clean_labelled((await session.run(HOOK_MARK)).only, MARKING_SETUP_HOOK, HOOK_MARK)


_SETUP_ALSO: "contextvars.ContextVar[str | None]" = contextvars.ContextVar(
    "_SETUP_ALSO", default=None
)
"""A command the marking hook also runs after its mark, set by :func:`setup_also_runs`."""


@contextlib.contextmanager
def setup_also_runs(command: str) -> Iterator[None]:
    """Have a hooked host opened inside this block also run *command* on each session it sets up."""
    token = _SETUP_ALSO.set(command)
    try:
        yield
    finally:
        _SETUP_ALSO.reset(token)


async def _mark_then(command: str, session: Any, ctx: Any) -> None:
    """:func:`_mark`, then *command* on the same session."""
    await _mark(session, ctx)
    clean_labelled((await session.run(command)).only, MARKING_SETUP_HOOK, command)


@contextlib.contextmanager
def marking_session_setup() -> Iterator[str]:
    """Register the marking hook for the life of one hooked host; yield its name.

    :func:`tests._fixtures.session_setup_hooks.temporary_session_setup`, under
    a name of this context's own, so two overlapping hooked hosts never share
    (and never remove) one registry entry. Inside :func:`setup_also_runs`,
    the hook also runs that block's command after its mark.
    """
    also = _SETUP_ALSO.get()
    hook = _mark if also is None else functools.partial(_mark_then, also)
    with temporary_session_setup(MARKING_SETUP_HOOK, hook=hook) as name:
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
    if isinstance(host, DockerContainerHost):
        return CONTAINER
    if isinstance(host, EmbeddedHost):
        return EMBEDDED
    return UNIX


def entry_creds(entry: "dict[str, Any]") -> "list[Cred]":
    """*entry*'s ``creds`` as the product's own ``Cred`` values, in order, built by the
    product's own model (``CredSpec.to_cred``): for a test that hands them to the product's
    resolvers, to pin this suite's own readings against them. No venue fact reads it."""
    return [CredSpec.model_validate(cred).to_cred() for cred in entry.get("creds", [])]


@dataclasses.dataclass(frozen=True)
class _Accounts:
    """The accounts a lab entry has over one term (:func:`_accounts_on`)."""

    login: "dict[str, Any] | None"
    """The cred a login over the term uses, one of *creds*; ``None`` where none applies."""

    creds: "list[dict[str, Any]]"
    """The one cred of each account, in cred order (:func:`_creds_on`)."""


def _accounts_on(entry: "dict[str, Any]", term: str, *, family: str) -> _Accounts:
    """The accounts *entry* has over *term*, each login's cred resolved once, and which of
    them a login is.

    It is the first account with a cred that applies to *term*, by
    :func:`cred_of`'s precedence (:func:`applies_to`;
    docs/configuration/host-sources.md, "Scoping a cred to a protocol"), read
    off the entry by this suite and never by the product's resolver it checks.
    A local or embedded host logs in with no cred, so it has no account here
    and nothing is read.

    Raises:
        LookupError: *entry* is a unix host's and declares no ``creds``, so
            the fact this reads is missing rather than False.
        ValueError: *family* is none this suite builds.
    """
    if family in (LOCAL_FAMILY, EMBEDDED):
        return _Accounts(login=None, creds=[])
    if family != UNIX:
        raise ValueError(f"unknown family {family!r}: cannot read its login's cred")
    creds = entry.get("creds")
    if creds is None:
        raise LookupError(f"lab entry {entry.get('name', entry)!r} declares no creds")
    won = _creds_on(entry, term)
    first = next((cred.get("login") for cred in creds if applies_to(cred, term)), None)
    login = next((cred for cred in won if cred.get("login") == first), None)
    return _Accounts(login=login, creds=won)


def _login_cred(entry: "dict[str, Any]", term: str, *, family: str) -> "dict[str, Any] | None":
    """The cred a login over *term* uses, read off *entry* (:func:`_accounts_on`)."""
    return _accounts_on(entry, term, family=family).login


def applies_to(cred: "dict[str, Any]", protocol: str) -> bool:
    """Whether a lab entry's *cred* applies to *protocol*: its ``protocols`` names it, or is
    absent or empty (unscoped), as the product reads a cred's scope. THE ONE PREDICATE every
    reader of a cred's scope here goes through."""
    return protocol in (cred.get("protocols") or [protocol])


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


def _creds_on(entry: "dict[str, Any]", term: str) -> "list[dict[str, Any]]":
    """The one cred each account of *entry* has over *term* (:func:`cred_of`), in cred order:
    THE ONE LIST the readers below class an account by, so none is of two classes."""
    creds = entry.get("creds", [])
    logins = dict.fromkeys(cred.get("login") for cred in creds)
    won = {id(cred_of(creds, login, term)) for login in logins}
    return [cred for cred in creds if id(cred) in won]


def switch_user_on(entry: "dict[str, Any]", term: str, *, family: str) -> "str | None":
    """A second user *entry*'s login over *term* can become, or ``None``.

    Read off the lab entry, as :func:`proxied_on` reads the login: the first
    account's cred over *term* (:func:`_creds_on`) that names a login other
    than root and the login's, carries a password and names no ``proxy`` --
    a plain account a session can be opened as, by its own ssh login or by
    ``su`` with that password. A local or embedded host has none.
    """
    accounts = _accounts_on(entry, term, family=family)
    if accounts.login is None:
        return None
    for cred in accounts.creds:
        name = cred.get("login")
        if name in (ROOT_LOGIN, accounts.login.get("login")) or "proxy" in cred:
            continue
        if cred.get("password"):
            return name
    return None


def root_cred_on(entry: "dict[str, Any]", term: str, *, family: str) -> bool:
    """Whether *entry* declares root over *term* with a password, so ``user="root"`` can be
    answered.

    Read off the lab entry, as :func:`switch_user_on` is: root's cred over
    *term* carries a password and no ``proxy``. Where none is
    declared otto refuses ``user="root"`` once ``su`` asks for a password
    (``LoginProxyError``), by design. A local or embedded host has none.
    """
    if family != UNIX:
        return False
    return any(
        cred.get("login") == ROOT_LOGIN and cred.get("password") and "proxy" not in cred
        for cred in _creds_on(entry, term)
    )


def proxy_users_on(entry: "dict[str, Any]", term: str, *, family: str) -> "tuple[ProxyUser, ...]":
    """Every user *entry* declares as reachable over *term* only through a proxy, in cred order.

    Read off the lab entry, as :func:`switch_user_on` is: an account's cred
    over *term* (:func:`_creds_on`) that names a ``proxy`` and is not the
    login's. Its ``via`` is the login's
    name where the cred names none: the user the proxy is typed from is then
    whoever the session logged in as. A local or embedded host has none.
    """
    accounts = _accounts_on(entry, term, family=family)
    login = accounts.login
    if login is None:
        return ()
    return tuple(
        ProxyUser(login=cred["login"], proxy=cred["proxy"], via=proxy_via(cred, login["login"]))
        for cred in accounts.creds
        if "proxy" in cred and cred.get("login") != login["login"]
    )


def server_refused_users_on(
    entry: "dict[str, Any]", term: str, *, family: str
) -> "tuple[str, ...]":
    """Every user *entry* declares over *term* as a login its server refuses, in cred order.

    Read off the lab entry, as :func:`switch_user_on` is: the account's cred over *term*
    (:func:`_creds_on`) carries no password and names no ``proxy``, which declares a login by
    ssh key or agent, and the account is neither root nor the login. The bed gives no such
    account a key, so its server refuses each one; this reads the bed's entries alone. A
    local or embedded host has none.
    """
    accounts = _accounts_on(entry, term, family=family)
    login = accounts.login
    if login is None:
        return ()
    return tuple(
        cred["login"]
        for cred in accounts.creds
        if not cred.get("password")
        and "proxy" not in cred
        and cred["login"] not in (ROOT_LOGIN, login.get("login"))
    )


def proxied_on(entry: "dict[str, Any]", term: str, *, family: str) -> bool:
    """Whether *entry*'s creds make a login over *term* a proxied one.

    Read off the LAB ENTRY itself, never through otto's own cred resolver,
    so what a venue expects is independent of the code that picks the
    login: the login over *term* is the first cred that applies to it
    (:func:`applies_to`;
    docs/configuration/host-sources.md, "Scoping a cred to a protocol"), and
    it is proxied when that cred names a ``proxy``.

    A local or embedded host cannot proxy a login, so it answers False
    without reading anything. The cred is :func:`_login_cred`'s, whose
    refusals this raises.
    """
    pick = _login_cred(entry, term, family=family)
    return pick is not None and "proxy" in pick
