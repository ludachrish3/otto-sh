# ruff: noqa: E501 -- the table's messages are otto's, kept whole so each reads as raised
"""The classification table: one entry per distinct refusal in the record, each with its class.

A refusal is an outcome ``refused`` (:data:`_outcome.REFUSED`), live or dry:
otto raised with nothing asked of the outside world. Its key is the error
type and the message as :func:`key_of` gives it, plus the scenario's family
where an entry names one (one message meaning two things on two families).

The classes are the spec's:

* ``cannot``: the device or a library makes it impossible; cites the
  ``Limitation`` that declares it.
* ``ruled``: refused by a ruling; cites where it is written, with its date.
* ``not-built``: possible and absent; names its open issue.
* ``unclassified``: nothing settles it yet. Counted, and pinned by a test.

A refusal the spec's table of changes calls a "Change" (today's behaviour,
to be changed by a later landing) is neither ``ruled`` nor ``cannot``: it is
``unclassified`` here, with the line of that table in :attr:`Entry.change`.

:data:`EARLIER_HISTORY` lists the refusals that only arise from earlier calls
on the same host, each with the unit test that covers it.
"""

import re
from dataclasses import dataclass
from typing import Any

from . import _outcome
from ._ledger import HarnessFault
from ._record import row_key

CANNOT = "cannot"
RULED = "ruled"
NOT_BUILT = "not-built"
UNCLASSIFIED = "unclassified"
CLASSES = (CANNOT, RULED, NOT_BUILT, UNCLASSIFIED)

_SYMBOL = re.compile(r"<R\d+>")
_UNKNOWN_LOGIN = re.compile(
    r"^(unknown login '(?P<login>[^']+)'; creds define: )(?P<creds>[^<].*)$"
)


_CRED_ITEM = re.compile(r"[^,\s\[]+(?: \[[^\]]*\])?")
"""One entry of a credential list: a login with its protocol scope, the scope's commas kept."""


def _named_login_creds(match: re.Match[str]) -> str:
    """The credential list of an unknown login's message, cut to what it says of that login.

    ``<none for 'U'>`` where no entry names U; else U's entries as listed, each with
    its protocol scope (``<'bob' [telnet]>``), in sorted order.
    """
    login = match["login"]
    own = sorted(
        item
        for item in _CRED_ITEM.findall(match["creds"])
        if item == login or item.startswith(f"{login} [")
    )
    said = ", ".join(f"'{login}'{item[len(login) :]}" for item in own)
    return match[1] + (f"<{said}>" if own else f"<none for '{login}'>")


def key_of(message: str) -> str:
    """A refusal's message as the table keys it: names kept, random parts symbolised.

    The record has already replaced every random part (markers, staging and
    session names, ids: ``_record.SYMBOL_PATTERNS``) by a symbol numbered in
    the order the call met it; here each symbol becomes ``<R>``, since its
    number depends on what else the call did. Everything else is kept: account
    and host names, and a port, which are facts of the scenario's world, not random.
    One named normalisation: an unknown login's credential list
    (``unknown login 'U'; creds define: ...``) is cut to what it says of U, whether U
    has an entry and for which protocols (:func:`_named_login_creds`). The rest of the
    list, and its order, are the world builder's and not part of what is refused.
    """
    return _UNKNOWN_LOGIN.sub(_named_login_creds, _SYMBOL.sub("<R>", message))


@dataclass(frozen=True)
class Refusal:
    """One refused outcome in a generated record."""

    scenario: str
    family: str
    row: str
    """The row's key (``_record.row_key``)."""
    run: str
    """``live`` or ``dry``."""
    type: str
    message: str
    """As :func:`key_of` gives it."""
    dry_only: bool = False
    """A dry refusal whose live call is not refused: part of the key, never merged
    with a live refusal of the same message."""


@dataclass(frozen=True)
class Entry:
    """One distinct refusal and its class."""

    type: str
    message: str
    """The message as :func:`key_of` gives it, matched whole."""
    cls: str
    family: str | None = None
    """Set only where one message means two things on two families."""
    cite: str = ""
    """``cannot``: the fact (the ``Limitation``); ``ruled``: the ruling, its date and where."""
    issue: int | None = None
    """``not-built``: the open issue."""
    what: str = ""
    """``not-built``: what is not built, in a reader's words (a verb on a kind of host)."""
    change: str = ""
    """``unclassified``: the spec's line that names today's refusal a change, if one does."""
    note: str = ""
    """``unclassified``: why nothing settles it."""
    dry_only: bool = False
    """Matches only a dry refusal whose live call is not refused (:attr:`Refusal.dry_only`)."""

    def matches(self, refusal: Refusal) -> bool:
        return (
            self.type == refusal.type
            and self.message == refusal.message
            and self.dry_only == refusal.dry_only
            and (self.family is None or self.family == refusal.family)
        )


def problems_of(entry: Entry) -> list[str]:
    """What *entry* lacks for its class; empty when it cites what its class requires."""
    if entry.cls not in CLASSES:
        return [f"unknown class {entry.cls!r}"]
    if entry.cls in (CANNOT, RULED) and not entry.cite.strip():
        return [f"a {entry.cls} entry cites nothing"]
    if entry.cls == NOT_BUILT and (entry.issue is None or not entry.what):
        return ["a not-built entry names no issue, or not what is missing"]
    if entry.cls == UNCLASSIFIED and not (entry.change or entry.note):
        return ["an unclassified entry says neither its change nor why nothing settles it"]
    return []


def find(refusal: Refusal, table: "tuple[Entry, ...]") -> Entry | None:
    """The entry of *table* for *refusal*, ``None`` where none matches; two is a fault."""
    found = [entry for entry in table if entry.matches(refusal)]
    if len(found) > 1:
        raise HarnessFault(
            f"{len(found)} entries for {refusal.type}: {refusal.message!r} "
            f"({refusal.scenario} {refusal.row} {refusal.run})"
        )
    return found[0] if found else None


def entry_for(refusal: Refusal, table: "tuple[Entry, ...]") -> Entry:
    """The one entry of *table* for *refusal*; none or more than one is a fault."""
    entry = find(refusal, table)
    if entry is None:
        raise HarnessFault(
            f"no entry for {refusal.type}: {refusal.message!r} "
            f"({refusal.scenario} {refusal.row} {refusal.run})"
        )
    return entry


def refusals_of(record: dict[str, Any], family: str) -> list[Refusal]:
    """Every refused outcome of a whole (not variant-stored) *record*, live and dry."""
    found = []
    for row in record["calls"]:
        live = row.get("live")
        live_refused = (
            live is not None and record["outcomes"][live["outcome"]]["outcome"] == _outcome.REFUSED
        )
        for run in ("live", "dry"):
            part = row.get(run)
            if part is None:
                continue
            outcome = record["outcomes"][part["outcome"]]
            if outcome["outcome"] != _outcome.REFUSED:
                continue
            found.append(
                Refusal(
                    scenario=record["scenario"]["id"],
                    family=family,
                    row=row_key(row),
                    run=run,
                    type=outcome["error"]["type"],
                    message=key_of(outcome["error"]["message"]),
                    dry_only=run == "dry" and not live_refused,
                )
            )
    return found


_SPEC = "docs/superpowers/specs/2026-12-08-host-access-layers-design.md"

_NO_TERMINAL_SWITCH = (
    f"Ruled 2026-11-22: on ssh, a session without a terminal refuses a switch of user "
    f"and sudo ({_SPEC}, 'The guarantee', part 5 'What is refused', and 'Constraints')"
)
_NO_TERMINAL_EXPECTS = (
    f"Ruled 2026-11-22: on ssh, exec without a terminal refuses expects ({_SPEC}, 'Constraints')"
)
_NO_TERMINAL_WITHDRAWN = (
    f"Ruled 2026-11-22: a proxied login or a session setup hook withdraws ssh's "
    f"no-terminal mode for the whole host ({_SPEC}, 'Constraints')"
)
_NO_TERMINAL_BY_NAME = (
    f"Ruled 2026-11-22: an explicit terminal mode a host cannot offer is refused by "
    f"name, and leaving the terminal out is an ssh mode ({_SPEC}, 'Constraints')"
)
_NO_USERS = (
    "Limitation embedded_host._NO_USERS (kind device, measured on Zephyr): the device "
    f"shell has no user accounts; {_SPEC}, part 5: 'An embedded host has no users', "
    "cannot"
)
_NO_SUDO = (
    "Limitation embedded_host._NO_SUDO (kind device, measured on Zephyr): the device shell "
    "has no privilege levels to elevate between, so ``sudo=`` cannot be honoured"
)
_LOCAL_LOGIN = 1837
"""Open: ``login`` is not built on the local host (BaseHost.run_login)."""
_RESTRUCTURE = 1826
"""Open: containers on any parent, named sessions on a console or embedded host."""

_EMBEDDED_LOGIN = 1836
"""Open: ``login`` is not built on an embedded host (EmbeddedHost.run_login)."""
_EMBEDDED_LOGIN_SITE = (
    "EmbeddedHost.run_login; ruled 2026-12-08 (the maintainer): every verb exists on "
    "every host type"
)

_NO_USERS_GENERIC = (
    "the device fact is real (embedded_host._NO_USERS), but this refusal does not come "
    "from that Limitation: it is a generic 'not supported' raise, where the spec asks "
    "for a refusal by name on a host with no users"
)
_LOGIN_UNKNOWN_SCOPED = (
    "U has a credential, for another protocol (telnet); the spec's row names only U with none"
)
_CHANGE_CONSOLE_TRANSFER = (
    "Change (parts 2 and 4): 'On a console, a transfer as a user other than the host's "
    "login is refused: it will not switch the one line' (UnixHost._refuse_console_transfer)"
)
_OPTIONS_MAY_BE_UNSUPPORTED = (
    "Ruled 2026-12-08 (the maintainer): every verb exists on every host type, and "
    "'Maybe not all options are supported there'. put/get with recursive=True on an "
    "embedded host (EmbeddedHost.get, EmbeddedHost.put) is such an option"
)
_CONTAINER_NO_TERMINAL = (
    "a container's run() and open_session() without a terminal: no other kind of "
    "container session is built, and no ruling or open issue says whether one will be"
)
_CONTAINER_SWITCH = (
    "a switch on a container's named session: the spec says a switch on a handle is the "
    "handle's to make, and which user a container's session runs as is not yet ruled; "
    "no row or issue rules this refusal"
)
_CONTAINER_SWITCH_DRY = (
    f"{_CONTAINER_SWITCH}; under a dry run only: the live call types into the session "
    "first and fails after the attempt"
)
_CHANGE_LOGIN_DIRECT = (
    "Change (part 2): 'login --user U works where U's chain starts from the account the "
    "connection is opened as, and is refused where it does not' (UnixHost.run_login)"
)
_CHANGE_LOGIN_UNKNOWN = (
    "Change (part 2): 'login --user U is refused as an unknown login where U has no "
    "credential (login_proxy.resolve_chain), though run(user=U) reaches the same user'"
)
_CHANGE_FTP_USER = "Change (parts 1 and 4): 'put and get with user= over ftp are refused (UnixHost.put, UnixHost.get)'"

TABLE: tuple[Entry, ...] = (
    Entry(
        "ConsoleError",
        "box: console is single-client (cs:4001, dial=direct); named sessions are not available on this term — use run() or exec(), or select another term",
        NOT_BUILT,
        issue=_RESTRUCTURE,
        what="a named session (`open_session()`) on a console",
    ),
    Entry(
        "LoginProxyError",
        "box: login is authenticated as 'alice', but --user 'bob' resolves to a direct login of 'bob'; starting a fresh connection as 'bob' is not supported.",
        UNCLASSIFIED,
        change=_CHANGE_LOGIN_DIRECT,
    ),
    Entry(
        "LoginProxyError",
        "box: login is authenticated as 'alice', but --user 'root' resolves to a direct login of 'root'; starting a fresh connection as 'root' is not supported.",
        UNCLASSIFIED,
        change=_CHANGE_LOGIN_DIRECT,
    ),
    Entry(
        "LoginProxyError",
        "box: login is authenticated as 'root', but --user 'bob' resolves to a direct login of 'bob'; starting a fresh connection as 'bob' is not supported.",
        UNCLASSIFIED,
        change=_CHANGE_LOGIN_DIRECT,
    ),
    Entry(
        "LoginProxyError",
        "unknown login 'bob'; creds define: <'bob' [telnet]>",
        UNCLASSIFIED,
        note=_LOGIN_UNKNOWN_SCOPED,
    ),
    Entry(
        "LoginProxyError",
        "unknown login 'erin'; creds define: <none for 'erin'>",
        UNCLASSIFIED,
        change=_CHANGE_LOGIN_UNKNOWN,
    ),
    Entry(
        "LoginProxyError",
        "unknown login 'root'; creds define: <none for 'root'>",
        UNCLASSIFIED,
        change=_CHANGE_LOGIN_UNKNOWN,
    ),
    Entry(
        "NotImplementedError",
        "Calc(user='worker'): box:api: as_user on session 'aux': a container session's user is fixed when it opens (docker exec -u); open the session as that user with open_session(name, user=...)",
        UNCLASSIFIED,
        note=_CONTAINER_SWITCH_DRY,
        dry_only=True,
    ),
    Entry(
        "NotImplementedError",
        "Calc(user='worker'): local:api: as_user on session 'aux': a container session's user is fixed when it opens (docker exec -u); open the session as that user with open_session(name, user=...)",
        UNCLASSIFIED,
        note=_CONTAINER_SWITCH,
    ),
    Entry(
        "NotImplementedError",
        "CalcAsNamed(user='worker'): box:api: as_user on session 'aux': a container session's user is fixed when it opens (docker exec -u); open the session as that user with open_session(name, user=...)",
        UNCLASSIFIED,
        note=_CONTAINER_SWITCH_DRY,
        dry_only=True,
    ),
    Entry(
        "NotImplementedError",
        "CalcAsNamed(user='worker'): local:api: as_user on session 'aux': a container session's user is fixed when it opens (docker exec -u); open the session as that user with open_session(name, user=...)",
        UNCLASSIFIED,
        note=_CONTAINER_SWITCH,
    ),
    Entry(
        "NotImplementedError",
        "DockerContainerHost persistent shell requires an SSH-based UnixHost parent; got LocalHost. Use exec() with chained `&&` commands instead, or configure an SSH-based parent.",
        NOT_BUILT,
        issue=_RESTRUCTURE,
        what="a session on a container whose parent is the local host",
    ),
    Entry(
        "NotImplementedError",
        "DockerContainerHost.login() requires an SSH-based parent host; got parent of type LocalHost.",
        NOT_BUILT,
        issue=_RESTRUCTURE,
        what="`login` on a container whose parent is the local host",
    ),
    Entry(
        "NotImplementedError",
        "Interactive sessions for embedded hosts are not yet implemented",
        NOT_BUILT,
        cite=_EMBEDDED_LOGIN_SITE,
        issue=_EMBEDDED_LOGIN,
        what="`login` on an embedded device",
    ),
    Entry(
        "NotImplementedError",
        "The 'LocalHost' class does not support interactive sessions",
        NOT_BUILT,
        issue=_LOCAL_LOGIN,
        what="`login` on the local host",
    ),
    Entry(
        "UnsupportedOptionError",
        "dev: sudo= is not supported on this host: The device shell has no privilege levels to elevate between: it offers no `sudo` or `su`, and every command already runs with the shell's one identity. Measured on Zephyr; a family for another RTOS declares its own measurement.",
        CANNOT,
        cite=_NO_SUDO,
    ),
    Entry(
        "UnsupportedOptionError",
        "dev: terminal= is not supported on this host: terminal=False is not available on an embedded host, whose console is a terminal",
        RULED,
        cite=_NO_TERMINAL_BY_NAME + " (EmbeddedHost._terminal_limitation)",
    ),
    Entry(
        "NotImplementedError",
        "box: get(user=...) over ftp — the ftp backend authenticates separately with its own creds",
        UNCLASSIFIED,
        change=_CHANGE_FTP_USER,
    ),
    Entry(
        "NotImplementedError",
        "box: put(user=...) over ftp — the ftp backend authenticates separately with its own creds",
        UNCLASSIFIED,
        change=_CHANGE_FTP_USER,
    ),
    Entry(
        "NotImplementedError",
        "box:api: switch_user on session 'aux': a container session's user is fixed when it opens (docker exec -u); open the session as that user with open_session(name, user=...)",
        UNCLASSIFIED,
        note=_CONTAINER_SWITCH_DRY,
        dry_only=True,
    ),
    Entry(
        "NotImplementedError",
        "local:api: switch_user on session 'aux': a container session's user is fixed when it opens (docker exec -u); open the session as that user with open_session(name, user=...)",
        UNCLASSIFIED,
        note=_CONTAINER_SWITCH,
    ),
    Entry(
        "UnsupportedOptionError",
        "box: terminal= is not supported on this host: terminal=False cannot answer prompts (expects=): they are answered on a terminal",
        RULED,
        cite=_NO_TERMINAL_EXPECTS,
    ),
    Entry(
        "UnsupportedOptionError",
        "box: terminal= is not supported on this host: terminal=False cannot reach a login that is proxied through another user",
        RULED,
        cite=_NO_TERMINAL_WITHDRAWN,
    ),
    Entry(
        "UnsupportedOptionError",
        "box: terminal= is not supported on this host: terminal=False cannot run as 'carol', who is reached by switching users on a terminal",
        RULED,
        cite=_NO_TERMINAL_SWITCH,
    ),
    Entry(
        "UnsupportedOptionError",
        "box: terminal= is not supported on this host: terminal=False cannot run the session setup 'host-record-hook', which is written for a terminal",
        RULED,
        cite=_NO_TERMINAL_WITHDRAWN,
    ),
    Entry(
        "UnsupportedOptionError",
        "box: terminal= is not supported on this host: terminal=False cannot switch users (user=, sudo=True, as_user(), switch_user()): the password prompt is answered on a terminal",
        RULED,
        cite=_NO_TERMINAL_SWITCH,
    ),
    Entry(
        "UnsupportedOptionError",
        "box: terminal= is not supported on this host: terminal=False needs an ssh transport; this host's is console",
        RULED,
        cite=_NO_TERMINAL_BY_NAME,
    ),
    Entry(
        "UnsupportedOptionError",
        "box: terminal= is not supported on this host: terminal=False needs an ssh transport; this host's is telnet",
        RULED,
        cite=_NO_TERMINAL_BY_NAME,
    ),
    Entry(
        "UnsupportedOptionError",
        "box:api: terminal= is not supported on this host: terminal=False is not available for a container's run() and open_session(); its exec() has none",
        UNCLASSIFIED,
        note=_CONTAINER_NO_TERMINAL,
    ),
    Entry(
        "UnsupportedOptionError",
        "dev: user= is not supported on this host: The device shell has no user accounts to switch to: it offers no `su`, `whoami` or `id`, and the console's one identity is the only one there is. Measured on Zephyr; a family for another RTOS declares its own measurement.",
        CANNOT,
        cite=_NO_USERS,
    ),
    Entry(
        "UnsupportedOptionError",
        "local:api: terminal= is not supported on this host: terminal=False is not available for a container's run() and open_session(); its exec() has none",
        UNCLASSIFIED,
        note=_CONTAINER_NO_TERMINAL,
    ),
    Entry(
        "ConsoleError",
        "box: console is single-client; a transfer runs on its one session as 'alice', so it cannot run as 'bob'",
        UNCLASSIFIED,
        change=_CHANGE_CONSOLE_TRANSFER,
    ),
    Entry(
        "NotImplementedError",
        "as_user is not supported on 'EmbeddedHost'",
        UNCLASSIFIED,
        note=_NO_USERS_GENERIC,
    ),
    Entry(
        "NotImplementedError",
        "dev: put(user=...) is not supported on EmbeddedHost — transfer ownership follows the connection's own identity",
        UNCLASSIFIED,
        note=_NO_USERS_GENERIC,
    ),
    Entry(
        "NotImplementedError",
        "dev: put(recursive=True) is not supported on EmbeddedHost — a console transfer of a tree needs its own measurement; transfer files one by one",
        RULED,
        cite=_OPTIONS_MAY_BE_UNSUPPORTED,
    ),
    Entry(
        "NotImplementedError",
        "dev: get(user=...) is not supported on EmbeddedHost — transfer ownership follows the connection's own identity",
        UNCLASSIFIED,
        note=_NO_USERS_GENERIC,
    ),
    Entry(
        "NotImplementedError",
        "dev: get(recursive=True) is not supported on EmbeddedHost — a console transfer of a tree needs its own measurement; transfer files one by one",
        RULED,
        cite=_OPTIONS_MAY_BE_UNSUPPORTED,
    ),
)
"""One entry per distinct refusal the record holds."""

EARLIER_HISTORY: tuple[tuple[str, str], ...] = (
    (
        "a session name in use",
        (
            "tests/unit/host/test_session_name_in_use.py"
            "::test_a_nested_open_of_one_name_is_refused_and_the_outer_session_lives"
        ),
    ),
    (
        "an application shell already attached",
        "tests/unit/host/test_app_shell.py::test_nested_attach_raises_without_disturbing_first_lock",
    ),
    (
        "a container session bound to another user: no such refusal today; the nearest is a name held by another user",
        (
            "tests/unit/host/test_docker_host.py"
            "::test_a_name_is_one_session_per_host_whichever_user_holds_it"
        ),
    ),
    (
        "a stopped container",
        "tests/unit/host/test_docker_host.py::test_a_down_placeholder_fails_fast_and_starts_nothing",
    ),
    (
        "a hook that re-enters",
        "tests/unit/host/test_host_session_setup_handle.py::test_close_is_refused_while_establishing",
    ),
)
"""The refusals that only arise from earlier calls: (what, ``path::test`` covering it)."""
