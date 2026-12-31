"""A ``login`` opened from Python lands as the user it is for, or opens where there are no users.

``test_identity_login_contract.py`` asks the logins a person makes on the command line. Two
kinds of login have no command line: one to a host whose OWN login is reached through
another account, which here is a leg (a copy of the lab entry the suite makes, in no lab
file), and one inside ``as_user()``, which is a row of its own
(``test_identity_login_as_user_contract.py``, by the functions here). Each is
``host.login()``, awaited in a child on a pseudo-terminal
(``tests/conformance/_login_child.py``, the ``library`` form) on the host the suite opens
for every other contract. An item makes one (:func:`login_of`), judged
in named parts (:class:`~tests.conformance._parts.Parts`):

- on each path leg a cell has, an item each (``proxied``, one switch from the account
  connected as, and ``chained``, two), naming no user:

  - ``<leg>/login/is-user``: the who-am-I command typed at the prompt answers exactly the
    leg's login;
  - ``<leg>/login/path``: the accounts on the session's own process ancestry are the leg's
    login and each of its hops
    (:func:`~tests.conformance._identity.judge_path`, as the command contract reads it);
  - ``<leg>/login/left``: left with ``exit``, the login ends: end of file, and the child
    exits 0;

- ``<user>/login/refused``: ``host.login(user=<user>)`` on the cell's own login, for a login the
  lab declares and the server refuses
  (:func:`~tests.conformance._options.server_refused_targets`), is denied by that server, as
  the command line's ``--user`` is owed
  (:func:`~tests.conformance._login_seen.judge_refused_login`). The account is first proved to
  be on the host;

- ``login/opens``: on an embedded host, which has no accounts, a login naming no user opens its
  shell, which shows a fresh word as it is typed and answers it
  (:func:`~tests.conformance._login_seen.judge_opened`). It is the only login such a host owes,
  and takes the console's one client.

Not asked here: the own-credential leg, whose terminal is the cell's own login, which the
command line's contract asks.

No unix host is asked on a console that serves one client
(:func:`~tests.conformance._console_safety.opens_a_single_client_console`): the login the
refusal is asked beside would share its one line. No console cell has a leg, and the command
line's contract asks the refusal there.

KNOWN BREAKS, each absorbed only in the shape it was measured in
(:func:`is_known_break`). A leg's login left with ``exit`` drops to the shell of the account
the last switch was typed from, the login still open until otto's escape ends it
(:func:`~tests.conformance._login_seen.known_drop`). A login naming one the server refuses is
refused by otto before it dials, so the server is never asked (:func:`refused_undialled`):
that refusal is the last error the child printed, whole, so another one raised after it is not
absorbed. Any other failure of those parts fails them under another name, which no expected
failure holds (:meth:`~tests.conformance._parts.Parts.bounded`).

Bed venue only (``tests/conformance/_venue.py``, ``BED_ONLY_MODULES``): a hermetic cell's
users are stand-ins, and the child resolves the bed's cells.
"""

import dataclasses
from collections.abc import Callable
from pathlib import Path

import pytest

from otto.host.identity import ROOT_LOGIN
from tests.conformance._console_safety import opens_a_single_client_console
from tests.conformance._entry import EMBEDDED, is_leg
from tests.conformance._identity import (
    accounts_proved,
    ancestry_command,
    asks_the_path,
    block_prefix,
    judge_path,
    login_prefix,
    passing_directions,
    server_refusal,
    whoami_command,
    wrong_walks,
)
from tests.conformance._known_failure import (
    AS_USER_LOGIN_ISSUE,
    LEFT_LOGIN_ISSUE,
    LOGIN_USER_ISSUE,
    KnownFailure,
)
from tests.conformance._login_seen import (
    DIRECT_LOGIN_SENTENCE,
    IS_USER,
    LEFT,
    REFUSED,
    Ending,
    LoginSeen,
    Printer,
    direct_login_refusal,
    dropped_left,
    enter_and_answer,
    enter_and_ask,
    judge_entered_as,
    judge_left,
    judge_opened,
    judge_refused_login,
    known_drop,
    part_name,
    passes,
    refused_undialled,
    reported_beside,
    seen_to_its_end,
    way_out_owed,
    wrong_entries,
    wrong_refusals,
    wrong_ways_out,
)
from tests.conformance._login_session import cli_login_cell, library_capture
from tests.conformance._options import REFUSED_USER, as_user_targets
from tests.conformance._parts import Parts, parts_failed
from tests.conformance._resolved import ResolvedCell
from tests.conformance._sample import cell_label

# The item's worst failing path, each wait at its bound.
#
# One login: the banner and prompt (_login_session.OPEN_S, 60 s); two typed values (ANSWER_S,
# 30 s each); the settle before exit (ANSWER_S, 30 s); the wait after exit (END_S, 30 s); one
# quiet read past the deadline of each of the three waits that end on quiet (QUIET_S, 0.5 s
# each, 1.5 s); the fallback escape (END_S for the disconnected line and END_S for the child,
# 60 s); and the capture's own exit (its 10 s grace, 30 s after the escape, 30 s after SIGTERM,
# the kill's two waits of controlling_pty.py's _REAP_TIMEOUT, 5 s each, and a 2 s final read,
# 82 s). That is 323.5 s, for the item's one login.
#
# The account check before them: the host and its setup road opened, each behind its
# connection probe (60 s, tests/conformance/_bed.py), 120 s; the setup road's who-am-I and one
# read of the account database, each within the 30 s command timeout, 60 s: 180 s. No file is
# placed and no console line is reset.
#
# 503.5 s in all; the mark leaves a tenth over it for what no bound covers (closing the hosts,
# starting the children). A login that is refused ends at once and a healthy one in seconds,
# so the mark is the arithmetic, not the run.
pytestmark = [pytest.mark.asyncio, pytest.mark.conformance, pytest.mark.timeout(560)]

PATH, OPENS = "path", "opens"
"""The kinds of part only this contract judges a login in, beside the shared ``IS_USER``,
``LEFT`` and ``REFUSED``; :func:`~tests.conformance._login_seen.part_name` makes each one's
name."""

_ITEM = "test_a_library_login_lands_as_the_user_it_is_for"


@dataclasses.dataclass(frozen=True)
class LibraryLogin:
    """One ``host.login()`` an item makes: on which host, in which block, and who it owes."""

    cell: ResolvedCell
    """The cell or the leg whose host it is opened on."""

    owed: "str | None"
    """The user the shell is; ``None`` on an embedded host, which has no accounts, and for a
    login otto refuses."""

    block: "str | None" = None
    """The user of the ``as_user()`` block it is opened in; ``None`` for no block."""

    named: "str | None" = None
    """The user the call names, one whose login the server refuses; ``None`` for a
    login naming no user."""

    @property
    def prefix(self) -> str:
        """The parts' name prefix: ``<leg>/login``, ``as-user/<user>/login``,
        ``<user>/login``, or ``login`` alone."""
        if self.named is not None:
            return f"{self.named}/login"
        if self.block is not None:
            return f"{block_prefix(self.block)}/login"
        return login_prefix(self.cell) if self.cell.leg else "login"

    @property
    def switched_from(self) -> "str | None":
        """The account the last switch to a leg's login is typed from; ``None`` off a leg."""
        return self.cell.hops[-1] if self.cell.hops else None

    @property
    def by_exit(self) -> bool:
        """Whether it is left with ``exit`` and judged on how it ends."""
        return self.block is None and way_out_owed(self.switched_from)


def described(login: LibraryLogin) -> str:
    """*login* as a failure message names it."""
    if login.block is not None:
        return f"host.login() inside as_user(user={login.block!r})"
    if login.named is not None:
        return f"host.login(user={login.named!r})"
    return f"host.login() on the {login.cell.leg or 'base'} login"


def block_user(resolved: ResolvedCell) -> "str | None":
    """The one user whose ``as_user()`` block a login is opened in: the first the cell
    names with a login of their own (:func:`~tests.conformance._options.as_user_targets`),
    other than the cell's own login, whom a login that ignored the block would answer too,
    and root; ``None`` where there is none."""
    left_out = (resolved.login, ROOT_LOGIN)
    return next(
        (target.user for target in as_user_targets(resolved) if target.user not in left_out),
        None,
    )


def login_of(resolved: ResolvedCell) -> "LibraryLogin | None":
    """THE ONE LOGIN *resolved*'s item makes, and who it owes: on a path leg the leg's own; on a
    base cell one naming the account the item asks for, which the server refuses; on an embedded
    host one naming no user. ``None`` on a base cell asked for no account: its own login is the
    command line's contract's."""
    if resolved.family == EMBEDDED:
        return LibraryLogin(resolved, None)
    if resolved.asked_login is not None:
        return LibraryLogin(resolved, None, named=resolved.asked_login)
    return LibraryLogin(resolved, resolved.login) if is_leg(resolved) else None


def block_login(resolved: ResolvedCell) -> LibraryLogin:
    """The login of the ``as_user()`` row's item, in the block of :func:`block_user`."""
    user = block_user(resolved)
    assert user is not None, f"{cell_label(resolved)}: no user to open a block for"
    return LibraryLogin(resolved, user, block=user)


def logs_in_from_python(resolved: ResolvedCell) -> bool:
    """A unix host a person logs in to (``cli_login_cell``), not ``hooked``, whose console, if
    that is its term, does not serve one client (``opens_a_single_client_console``)."""
    return (
        cli_login_cell(resolved)
        and not resolved.hooked
        and not opens_a_single_client_console(resolved)
    )


def opens_in_a_block(resolved: ResolvedCell) -> bool:
    """A unix host a login from Python is asked on (``logs_in_from_python``), reached as its own
    login, with a user of their own login to name in ``as_user()`` (``block_user``)."""
    return (
        logs_in_from_python(resolved) and not is_leg(resolved) and block_user(resolved) is not None
    )


def applicable_cell(resolved: ResolvedCell) -> bool:
    """A unix host a login from Python is asked on (``logs_in_from_python``), on a login reached
    through a proxy or for a login its server refuses (``login_of``); or an
    embedded host, whose console serves one client and whose one login is all the item opens."""
    if resolved.family == EMBEDDED:
        return True
    return logs_in_from_python(resolved) and login_of(resolved) is not None


def part_kinds(login: LibraryLogin) -> "list[str]":
    """The kinds of part *login* is judged in, in order."""
    if login.named is not None:
        return [REFUSED]
    if login.owed is None:
        return [OPENS]
    path = [PATH] if asks_the_path(login.cell) else []
    return [IS_USER, *path, *([LEFT] if login.by_exit else [])]


def broken_kind(login: LibraryLogin) -> "str | None":
    """The kind of *login*'s part a filed defect fails today: a leg's way out, who a login
    inside ``as_user()`` is, and the denial of a login the server refuses."""
    if login.block is not None:
        return IS_USER
    if login.named is not None:
        return REFUSED
    return LEFT if login.by_exit else None


_BROKEN = {
    LEFT: (
        "leaving a login reached through a proxy with exit drops to the shell the last switch was "
        f"typed from (#{LEFT_LOGIN_ISSUE})"
    ),
    IS_USER: (
        f"a login inside as_user() opens as the host's login, not the block's user "
        f"(#{AS_USER_LOGIN_ISSUE})"
    ),
    REFUSED: (
        "a login naming one the server refuses is refused by otto before it dials, so the server "
        f"is not asked (#{LOGIN_USER_ISSUE})"
    ),
}
"""The filed defect each broken kind of part (:func:`broken_kind`) fails by."""


def parts_of(login: LibraryLogin) -> "list[str]":
    """Every part *login* is judged in, in order."""
    return [part_name(login, kind) for kind in part_kinds(login)]


def known_break(login: LibraryLogin) -> "KnownFailure | None":
    """The part of *login* its filed defect breaks (:func:`broken_kind`), as a known failure."""
    kind = broken_kind(login)
    if kind is None:
        return None
    return KnownFailure(reason=_BROKEN[kind], raises=parts_failed(part_name(login, kind)))


def asked_parts(resolved: ResolvedCell, test_name: str) -> "list[str]":
    """Every part *test_name* asks on *resolved*."""
    login = login_of(resolved)
    return [] if login is None else parts_of(login)


def expected_item_failure(resolved: ResolvedCell, test_name: str) -> "KnownFailure | None":
    """The part of the item's login its filed defect breaks (:func:`known_break`)."""
    if test_name != _ITEM or not applicable_cell(resolved):
        return None
    login = login_of(resolved)
    return None if login is None else known_break(login)


def is_known_break(login: LibraryLogin, kind: str, seen: LoginSeen) -> bool:
    """Whether a failure of *login*'s part of *kind* has its filed defect's measured shape.

    A leg's way out: the drop to the account the last switch was typed from, left by otto's
    escape with status 0 (:func:`~tests.conformance._login_seen.known_drop`). A login inside
    ``as_user()``: a login that opened and ended as owed, whose who-am-I answers exactly the
    host's login. A login the server refuses: otto's refusal before it dials
    (:func:`refused_undialled`). Any other part has no defect to be bounded to, so its failure
    is its own.
    """
    if kind != broken_kind(login):
        return True
    if kind == LEFT:
        return known_drop(login.cell, login.switched_from, seen)
    if kind == REFUSED:
        user, connected = login.named or "", login.cell.login or ""
        message = direct_login_refusal(user, direct=user, login=connected)
        return refused_undialled(seen, message, by=Printer.PYTHON)
    host_login = login.cell.login
    assert host_login is not None
    return passes(lambda: judge_entered_as(seen, host_login, "", ""))


def judge_walked(login: LibraryLogin, seen: LoginSeen) -> None:
    """The login's own process ancestry is the leg's path
    (:func:`~tests.conformance._identity.judge_path`)."""
    label = f"{cell_label(login.cell)}: {described(login)}"
    assert seen.walked is not None, f"{label} opened no shell to walk: {seen.terminal!r}"
    judge_path(seen.walked, login.cell, label)


def part_judges(login: LibraryLogin, seen: LoginSeen) -> "dict[str, Callable[[], None]]":
    """THE ONE MAP of *login*'s parts (:func:`part_kinds`) to their judges on *seen*."""
    label, what = cell_label(login.cell), described(login)
    judges: "dict[str, Callable[[], None]]" = {
        IS_USER: lambda: judge_entered_as(seen, login.owed or "", label, what),
        PATH: lambda: judge_walked(login, seen),
        LEFT: lambda: judge_left(login.cell, seen, label, what),
        REFUSED: lambda: judge_refused_login(
            seen, server_refusal(login.cell, login.named or ""), label, what, by=Printer.PYTHON
        ),
        OPENS: lambda: judge_opened(seen, label, what),
    }
    return {kind: judges[kind] for kind in part_kinds(login)}


def judge_into(parts: Parts, login: LibraryLogin, seen: LoginSeen) -> None:
    """Judge *seen* in each of *login*'s parts, a filed defect's part under its own name only
    where it broke as that defect does (:func:`is_known_break`)."""
    for kind, judge in part_judges(login, seen).items():
        with parts.bounded(part_name(login, kind), is_known_break(login, kind, seen)):
            judge()


def see_login(login: LibraryLogin, directory: Path) -> LoginSeen:
    """*login*, made in a capture of its own under *directory*, the whole of its life."""
    cell = login.cell
    capture = library_capture(cell, directory, as_user=login.block, user=login.named)
    if login.owed is None and login.named is None:
        return seen_to_its_end(capture, lambda: enter_and_answer(capture, cell))
    typed = {} if login.named is not None else {"whoami": whoami_command(cell)}
    if asks_the_path(cell):
        typed["walked"] = ancestry_command(cell)
    return seen_to_its_end(
        capture, lambda: enter_and_ask(capture, cell, typed, by_exit=login.by_exit)
    )


@pytest.mark.entries("login")
@pytest.mark.legs("proxied", "chained")
@pytest.mark.logins("unnamed", "server-refused")
@pytest.mark.observable(
    "for host.login() called from Python on a pseudo-terminal, naming no user -- on the host's "
    "login reached through one switch, and through two where the host declares a user reached "
    "by a proxy -- the who-am-I command typed "
    "at its prompt answers exactly the proxied login, "
    "the accounts on the session's own process ancestry are the ones the switches pass "
    "through, and the login ends when it is left with exit; host.login(user=) naming a "
    "declared login the server refuses is denied by that server, by name, and no switch is "
    "started; on an "
    "embedded host, which has no accounts, a login naming no user opens a shell that answers"
)
async def test_a_library_login_lands_as_the_user_it_is_for(
    resolved_cell: ResolvedCell, tmp_path: Path
) -> None:
    """The login from Python lands as the user it is for; a part each thing it owes."""
    login = login_of(resolved_cell)
    assert login is not None
    parts = Parts(cell_label(resolved_cell), parts_of(login))
    with reported_beside([], parts):
        if login.named is not None:
            await accounts_proved(resolved_cell)
        judge_into(parts, login, see_login(login, tmp_path / "login"))
    parts.finish()


# ==========================================================================
# POSITIVE CONTROL -- proof that this observable CAN GO RED on this cell
# ==========================================================================


@pytest.mark.entries("login")
@pytest.mark.legs("proxied", "chained")
@pytest.mark.logins("unnamed", "server-refused")
@pytest.mark.positive_control("identity-login-library")
async def test_control_another_account_a_skipped_hop_or_an_open_shell_is_refused(
    resolved_cell: ResolvedCell, tmp_path: Path
) -> None:
    """Each judge of the item's one login passes an honest login and refuses each wrong one.

    One login: the item's own on a leg and on an embedded host, else one naming no user. On a
    leg the who-am-I judge passes its answer and refuses it as the account connected as and as
    a stranger; the path judge passes its walk and refuses each walk that skips an
    account; the way-out judge refuses each wrong ending, the shell still open after
    ``exit`` among them; and the bound of the filed defect refuses another drop
    (:func:`control_offers`). For a login the server refuses, the judge and the bound of its
    filed defect are offered transcripts made for it, the opened login among them
    (:func:`_refused_offers`). No product is patched.

    An embedded host has no accounts: its one judge passes the login, and refuses it in each
    way it could have gone wrong (:func:`embedded_offers`).
    """
    asked = login_of(resolved_cell)
    assert asked is not None
    label = cell_label(resolved_cell)
    if asked.named is not None:
        login, seen = see_the_hosts_login(resolved_cell, tmp_path)
        wrong = _refused_offers(resolved_cell, asked, seen, label)
        wrong |= wrong_entries(seen, login.owed or "", label)
    elif asked.owed is None:
        seen = see_login(asked, tmp_path / "login")
        judge_opened(seen, label, "the honest login")
        wrong = embedded_offers(asked, seen)
    else:
        seen = see_login(asked, tmp_path / "login")
        wrong = control_offers(asked, seen)
    passed = await passing_directions(wrong)
    assert not passed, f"{label}: the judges passed {passed}"


def see_the_hosts_login(
    resolved: ResolvedCell, directory: Path
) -> "tuple[LibraryLogin, LoginSeen]":
    """A login naming no user, in no block, on *resolved*: it lands as the host's login, and is
    what a control makes its transcripts from where the item's own login does not land."""
    assert resolved.login is not None
    login = LibraryLogin(resolved, resolved.login)
    return login, see_login(login, directory / "login")


def _whoami(seen: LoginSeen, user: str) -> LoginSeen:
    """*seen*, an honest login, answering *user* and left with otto's escape."""
    assert seen.whoami is not None
    answer = dataclasses.replace(seen.whoami, output=user)
    return dataclasses.replace(seen, whoami=answer, left=None, code=0)


def _refuse_unless_known(login: LibraryLogin, kind: str, seen: LoginSeen) -> None:
    """Raise where *seen* is not what *login*'s filed defect does to its part of *kind*."""
    assert is_known_break(login, kind, seen), f"{part_name(login, kind)}: not the known break"


def control_offers(login: LibraryLogin, seen: LoginSeen) -> "dict[str, Callable[[], None]]":
    """The wrong offers the judges and the bound of *login*, a leg's, must refuse, by name, made
    from *seen*, its honest transcript; what each must accept is checked here."""
    label = cell_label(login.cell)
    owed, dropped_to = login.owed or "", login.switched_from
    assert dropped_to is not None
    wrong = wrong_entries(seen, owed, label)
    wrong["the who-am-I of the account the last switch was typed from"] = lambda: judge_entered_as(
        _whoami(seen, dropped_to), owed, label, "c"
    )
    if asks_the_path(login.cell):
        judge_walked(login, seen)
        assert seen.walked is not None
        wrong |= wrong_walks(
            seen.walked,
            login.cell,
            lambda walk: judge_walked(login, dataclasses.replace(seen, walked=walk)),
        )
    if login.by_exit:
        wrong |= wrong_ways_out(login.cell, seen, dropped_to)
        known, stranger, stuck = (
            dataclasses.replace(seen, left=left)
            for left in (
                dropped_left(login.cell, dropped_to),
                dropped_left(login.cell, REFUSED_USER),
                dropped_left(login.cell, dropped_to, fallback=Ending(code=None, escaped=True)),
            )
        )
        _refuse_unless_known(login, LEFT, known)
        wrong["a drop to another account taken for the known one"] = lambda: _refuse_unless_known(
            login, LEFT, stranger
        )
        wrong["a drop otto's escape could not end taken for the known one"] = lambda: (
            _refuse_unless_known(login, LEFT, stuck)
        )
    return wrong


def block_offers(login: LibraryLogin, seen: LoginSeen) -> "dict[str, Callable[[], None]]":
    """The same for *login*, inside ``as_user()``: *seen* is the host's own login, which is what
    the filed defect makes of it, and the block's user's is made from it."""
    label, user, host_login = cell_label(login.cell), login.owed or "", login.cell.login or ""
    judge_entered_as(seen, host_login, label, "the host's login")
    as_stranger = _whoami(seen, REFUSED_USER)
    _refuse_unless_known(login, IS_USER, seen)
    return wrong_entries(_whoami(seen, user), user, label) | {
        "the host's login inside as_user()": lambda: judge_entered_as(seen, user, label, "c"),
        "a third account taken for the known break": lambda: _refuse_unless_known(
            login, IS_USER, as_stranger
        ),
    }


def _refused_offers(
    resolved: ResolvedCell, login: LibraryLogin, opened: LoginSeen, label: str
) -> "dict[str, Callable[[], None]]":
    """The wrong offers the judge of *login*, one the server refuses, and the bound of its
    filed defect must refuse; *opened* is a login that landed."""
    user = login.named or ""
    refusal = server_refusal(resolved, user)
    names = {"host": "h", "login": resolved.login, "user": user}
    said, through_root = (
        f"LoginProxyError: {DIRECT_LOGIN_SENTENCE.format(**names, direct=direct)}"
        for direct in (user, ROOT_LOGIN)
    )
    today = LoginSeen(entered=False, code=1, terminal=f"{said}\r\n")
    _refuse_unless_known(login, REFUSED, today)
    others = {
        "another error": "ConnectionError: refused",
        "an error raised after it": f"{said}\r\n\r\nRuntimeError: closing failed",
        "it, once a switch was started": f"[otto] proxying to {user}...\r\n{said}",
        "it, once sudo was asked": f"sudo: a password is required\r\n{said}",
        "a chain that starts from root": through_root,
        "the refusal of another account": said.replace(user, REFUSED_USER),
        "its words, with no class named": said.replace("LoginProxyError", "error", 1),
        "its words, from a class of that name in another module": f"other.{said}",
    }
    return wrong_refusals(opened, refusal, label, by=Printer.PYTHON) | {
        f"{name}, taken for otto's known refusal of {user}": lambda text=text: _refuse_unless_known(
            login, REFUSED, dataclasses.replace(today, terminal=f"{text}\r\n")
        )
        for name, text in others.items()
    }


def embedded_offers(login: LibraryLogin, seen: LoginSeen) -> "dict[str, Callable[[], None]]":
    """The wrong offers the judge of an embedded host's login must refuse, by name: *seen*, the
    control's honest *login*, with one thing about it changed in each."""
    label = cell_label(login.cell)
    wrong = {
        "no shell": dataclasses.replace(seen, entered=False),
        "a shell that did not answer": dataclasses.replace(seen, answered=False),
        "a shell that did not show what was typed": dataclasses.replace(seen, echoed=False),
        "a shell whose leaving failed": dataclasses.replace(seen, leave_fault="stuck"),
        "a shell whose capture could not end": dataclasses.replace(seen, end_fault="stuck"),
        "a shell that ended non-zero": dataclasses.replace(seen, code=1),
    }
    return {
        f"{name}, offered as an opened login": lambda made=made: judge_opened(made, label, "c")
        for name, made in wrong.items()
    }
