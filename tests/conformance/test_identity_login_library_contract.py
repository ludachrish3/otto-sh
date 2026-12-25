"""A ``login`` opened from Python lands as the user it is for, or opens where there are no users.

``test_identity_login_contract.py`` asks the logins a person makes on the command line. Two
of the logins here have no command line: one to a host whose OWN login is reached through
another account, which here is a leg (a copy of the lab entry the suite makes, in no lab
file), and one inside ``as_user()``. Each is ``host.login()``, awaited in a child on a
pseudo-terminal (``tests/conformance/_login_child.py``, the ``library`` form) on the host the
suite opens for every other contract. :func:`logins_made` is THE ONE TABLE of them, judged
in named parts (:class:`~tests.conformance._parts.Parts`):

- on each path leg the cell has (``proxied``, one switch from the account connected as, and
  ``chained``, two), naming no user:

  - ``<leg>/login/is-user``: the who-am-I command typed at the prompt answers exactly the
    leg's login;
  - ``<leg>/login/path``: the accounts on the session's own process ancestry are the leg's
    login and each of its hops
    (:func:`~tests.conformance._identity.judge_path`, as the command contract reads it);
  - ``<leg>/login/left``: left with ``exit``, the login ends: end of file, and the child
    exits 0;

- ``as-user/<user>/login/is-user``: a login naming no user, inside ``as_user(user=<user>)``
  on the cell's own login, lands as the block's user. ONE user a cell, the first other
  than the cell's login and root with a login of their own (:func:`block_user`): ``login``
  either reads the block or does not, whoever the block names, so a second user would buy a
  second login and no second answer.
  Root is left out because the block cannot be entered where no password is declared for
  root, which the command contract judges;

- ``<user>/login/refused``: ``host.login(user=<user>)`` on the cell's own login, for a login the
  lab declares and the server refuses
  (:func:`~tests.conformance._options.server_refused_targets`), is denied by that server, as
  the command line's ``--user`` is owed
  (:func:`~tests.conformance._login_seen.judge_refused_login`). The account is first proved to
  be on the host;

- ``login/opens``: on an embedded host, which has no accounts, a login naming no user opens its
  shell, which answers a fresh word (:func:`~tests.conformance._login_seen.judge_opened`). It
  is the only login such a host owes, and made alone it takes the console's one client.

Not asked here:

- the own-credential leg, whose terminal is the cell's own login, which the command line's
  contract asks;
- how a login inside ``as_user()`` is left, and the block on a leg.

No unix host is asked on a console that serves one client
(:func:`~tests.conformance._console_safety.opens_a_single_client_console`): the block's own
session and the login would share its one line. No console cell has a leg, and the command
line's contract asks the refusal there.

KNOWN BREAKS, each absorbed only in the shape it was measured in
(:func:`is_known_break`). A leg's login left with ``exit`` drops to the shell of the account
the last switch was typed from, the login still open until otto's escape ends it
(:func:`~tests.conformance._login_seen.known_drop`). A login inside ``as_user()`` is whole
in every way but one: it answers the host's login. A login naming one the server refuses is
refused by otto before it dials, so the server is never asked (:func:`refused_undialled`). A
login on an embedded host raises ``NotImplementedError`` before it dials
(:func:`refused_as_unbuilt`). Each of these two is the last error the child printed, whole, so
another one raised after it is not absorbed. Any other failure of
those parts fails them under another name, which no expected failure holds
(:meth:`~tests.conformance._parts.Parts.bounded`).

Bed venue only (``tests/conformance/_venue.py``, ``BED_ONLY_MODULES``): a hermetic cell's
users are stand-ins, and the child resolves the bed's cells.
"""

import dataclasses
import re
from collections.abc import Callable
from pathlib import Path

import pytest

from otto.host.identity import ROOT_LOGIN
from tests.conformance._console_safety import opens_a_single_client_console
from tests.conformance._entry import EMBEDDED, MARKABLE_LEGS, is_leg, leg_of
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
    EMBEDDED_LOGIN_ISSUE,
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
    ended_raising,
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
    wrong_refusals,
    wrong_ways_out,
)
from tests.conformance._login_session import cli_login_cell, library_capture
from tests.conformance._options import REFUSED_USER, as_user_targets, server_refused_targets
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
# 82 s). That is 323.5 s a login, and the largest table on the bed's cells makes four:
# 1294 s.
#
# The account check before them: the host and its setup road opened, each behind its
# connection probe (60 s, tests/conformance/_bed.py), 120 s; the setup road's who-am-I and one
# read of the account database, each within the 30 s command timeout, 60 s: 180 s. No file is
# placed and no console line is reset.
#
# 1474 s in all; the mark leaves a tenth over it for what no bound covers (closing the hosts,
# starting the children). A login that is refused ends at once and a healthy one in seconds,
# so the mark is the arithmetic, not the run.
pytestmark = [pytest.mark.asyncio, pytest.mark.conformance, pytest.mark.timeout(1650)]

PATH, OPENS = "path", "opens"
"""The kinds of part only this contract judges a login in, beside the shared ``IS_USER``,
``LEFT`` and ``REFUSED``; :func:`~tests.conformance._login_seen.part_name` makes each one's
name."""

UNBUILT_SENTENCE = "Interactive sessions for embedded hosts are not yet implemented"
"""What otto raises today for a login on an embedded host."""

_ITEM = "test_a_library_login_lands_as_the_user_it_is_for"


@dataclasses.dataclass(frozen=True)
class LibraryLogin:
    """One ``host.login()`` the item makes: on which host, in which block, and who it owes."""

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
    """The one user whose ``as_user()`` block the item opens a login in: the first the cell
    names with a login of their own (:func:`~tests.conformance._options.as_user_targets`),
    other than the cell's own login, whom a login that ignored the block would answer too,
    and root; ``None`` where there is none."""
    left_out = (resolved.login, ROOT_LOGIN)
    return next(
        (target.user for target in as_user_targets(resolved) if target.user not in left_out),
        None,
    )


def logins_made(resolved: ResolvedCell) -> "list[LibraryLogin]":
    """THE ONE TABLE of the logins the item makes on *resolved*, in order, and who each owes:
    one on each path leg it has, one inside ``as_user()`` where it names a user, and one naming
    each user whose declared login the server refuses. On an embedded host, one naming no user."""
    if resolved.family == EMBEDDED:
        return [LibraryLogin(resolved, None)]
    legs = [leg for leg in (leg_of(resolved, name) for name in MARKABLE_LEGS) if leg is not None]
    made = [LibraryLogin(leg, leg.login) for leg in legs if leg.login is not None]
    user = block_user(resolved)
    if user is not None:
        made.append(LibraryLogin(resolved, user, block=user))
    made += [
        LibraryLogin(resolved, None, named=target.user)
        for target in server_refused_targets(resolved)
    ]
    return made


def applicable_cell(resolved: ResolvedCell) -> bool:
    """A unix host a person logs in to (``cli_login_cell``), not ``hooked``, not itself a leg
    (the item opens its legs itself), whose console, if that is its term, does not serve one
    client (``opens_a_single_client_console``), with a login to make (``logins_made``); or an
    embedded host, whose console serves one client and whose one login is all the item opens."""
    if resolved.family == EMBEDDED:
        return True
    return (
        cli_login_cell(resolved)
        and not resolved.hooked
        and not is_leg(resolved)
        and not opens_a_single_client_console(resolved)
        and bool(logins_made(resolved))
    )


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
    inside ``as_user()`` is, the denial of a login the server refuses, and an embedded
    host's login."""
    if login.block is not None:
        return IS_USER
    if login.named is not None:
        return REFUSED
    if login.owed is None:
        return OPENS
    return LEFT if login.by_exit else None


def expected_item_failure(resolved: ResolvedCell, test_name: str) -> "KnownFailure | None":
    """The part of each login its filed defect breaks (:func:`broken_kind`), as one known
    failure."""
    if test_name != _ITEM or not applicable_cell(resolved):
        return None
    broken = [(login, broken_kind(login)) for login in logins_made(resolved)]
    names = [part_name(login, kind) for login, kind in broken if kind is not None]
    if not names:
        return None
    why = []
    if any(kind == LEFT for _, kind in broken):
        why.append(
            f"leaving a login reached through a proxy with exit drops to the shell the last "
            f"switch was typed from (#{LEFT_LOGIN_ISSUE})"
        )
    if any(login.block is not None for login, _ in broken):
        why.append(
            f"a login inside as_user() opens as the host's login, not the block's user "
            f"(#{AS_USER_LOGIN_ISSUE})"
        )
    if any(kind == REFUSED for _, kind in broken):
        why.append(
            f"a login naming one the server refuses is refused by otto before it dials, so the "
            f"server is not asked (#{LOGIN_USER_ISSUE})"
        )
    if any(kind == OPENS for _, kind in broken):
        why.append(f"login on an embedded host is not built (#{EMBEDDED_LOGIN_ISSUE})")
    return KnownFailure(reason="; ".join(why), raises=parts_failed(*names))


def refused_as_unbuilt(seen: LoginSeen) -> bool:
    """Whether *seen* is a login otto refused as not built before it dialled: the child ended
    with that error, whole (:data:`UNBUILT_SENTENCE`), and nothing after it."""
    return ended_raising(seen, NotImplementedError, re.escape(UNBUILT_SENTENCE), by=Printer.PYTHON)


def is_known_break(login: LibraryLogin, kind: str, seen: LoginSeen) -> bool:
    """Whether a failure of *login*'s part of *kind* has its filed defect's measured shape.

    A leg's way out: the drop to the account the last switch was typed from, left by otto's
    escape with status 0 (:func:`~tests.conformance._login_seen.known_drop`). A login inside
    ``as_user()``: a login that opened and ended as owed, whose who-am-I answers exactly the
    host's login. A login the server refuses: otto's refusal before it dials
    (:func:`refused_undialled`). A login on an embedded host: the refusal of one not built
    (:func:`refused_as_unbuilt`). Any other part has no defect to be bounded to, so its
    failure is its own.
    """
    if kind != broken_kind(login):
        return True
    if kind == LEFT:
        return known_drop(login.cell, login.switched_from, seen)
    if kind == OPENS:
        return refused_as_unbuilt(seen)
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
@pytest.mark.observable(
    "for host.login() called from Python on a pseudo-terminal, naming no user -- on the host's "
    "login reached through one switch, and through two where the host declares a user reached "
    "by a proxy, and inside as_user() for one user the host names -- the who-am-I command typed "
    "at its prompt answers exactly the proxied login, or the block's user; on a proxied login "
    "the accounts on the session's own process ancestry are the ones the switches pass "
    "through, and the login ends when it is left with exit; host.login(user=) naming a "
    "declared login the server refuses is denied by that server, by name, and no switch is "
    "started; on an "
    "embedded host, which has no accounts, a login naming no user opens a shell that answers"
)
async def test_a_library_login_lands_as_the_user_it_is_for(
    resolved_cell: ResolvedCell, tmp_path: Path
) -> None:
    """Each login from Python lands as the user it is for; a part each."""
    parts = Parts(cell_label(resolved_cell))
    with reported_beside([], parts):
        await accounts_proved(resolved_cell)
        for index, login in enumerate(logins_made(resolved_cell)):
            judge_into(parts, login, see_login(login, tmp_path / f"login-{index}"))
    parts.finish()


# ==========================================================================
# POSITIVE CONTROL -- proof that this observable CAN GO RED on this cell
# ==========================================================================


@pytest.mark.entries("login")
@pytest.mark.positive_control("identity-login-library")
async def test_control_another_account_a_skipped_hop_or_an_open_shell_is_refused(
    resolved_cell: ResolvedCell, tmp_path: Path
) -> None:
    """Each judge the item uses passes an honest login and refuses a wrong one.

    One login, naming no user, on the cell's first leg, or on the cell itself where it has
    none. The who-am-I judge passes its answer and refuses it as the account connected as
    and as a stranger; the path judge passes its walk and refuses each walk that skips an
    account; the way-out judge refuses each wrong ending, the shell still open after
    ``exit`` among them. The judge of a login inside ``as_user()``, and the bounds of both
    filed defects, are offered values made from that login (:func:`control_offers`), and so
    is the judge of a refused login. No product is patched.

    An embedded host makes no login today, so its judge and its bound are offered made
    values alone (:func:`embedded_offers`).
    """
    if resolved_cell.family == EMBEDDED:
        (login,) = logins_made(resolved_cell)
        passed = await passing_directions(embedded_offers(login))
        assert not passed, f"{cell_label(resolved_cell)}: the judges passed {passed}"
        return
    login = control_login(resolved_cell)
    label = cell_label(login.cell)
    seen = see_login(login, tmp_path / "login")
    assert login.owed is not None
    judge_entered_as(seen, login.owed, label, "the honest login")
    if asks_the_path(login.cell):
        judge_walked(login, seen)
    passed = await passing_directions(control_offers(resolved_cell, login, seen))
    assert not passed, f"{label}: the judges passed {passed}"


def control_login(resolved: ResolvedCell) -> LibraryLogin:
    """The control's one login: the item's first on a leg, else the cell's own, in no block."""
    assert resolved.login is not None
    legs = (made for made in logins_made(resolved) if made.cell.leg)
    return next(legs, LibraryLogin(resolved, resolved.login))


def _whoami(seen: LoginSeen, user: str) -> LoginSeen:
    """*seen*, an honest login, answering *user* and left with otto's escape."""
    assert seen.whoami is not None
    answer = dataclasses.replace(seen.whoami, output=user)
    return dataclasses.replace(seen, whoami=answer, left=None, code=0)


def _refuse_unless_known(login: LibraryLogin, kind: str, seen: LoginSeen) -> None:
    """Raise where *seen* is not what *login*'s filed defect does to its part of *kind*."""
    assert is_known_break(login, kind, seen), f"{part_name(login, kind)}: not the known break"


def control_offers(
    resolved: ResolvedCell, login: LibraryLogin, seen: LoginSeen
) -> "dict[str, Callable[[], None]]":
    """The wrong offers the item's judges and bounds must refuse, by name, made from *seen*,
    the control's honest *login*; what each must accept is checked here."""
    label = cell_label(login.cell)
    owed = login.owed or ""
    wrong: "dict[str, Callable[[], None]]" = {
        "a stranger's who-am-I": lambda: judge_entered_as(seen, REFUSED_USER, label, "c"),
    }
    dropped_to = login.switched_from
    if dropped_to is not None:
        wrong["the who-am-I of the account the last switch was typed from"] = lambda: (
            judge_entered_as(_whoami(seen, dropped_to), owed, label, "c")
        )
    if asks_the_path(login.cell):
        assert seen.walked is not None
        wrong |= wrong_walks(seen.walked, login.cell, label)
    if login.by_exit:
        assert dropped_to is not None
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
    block = next((made for made in logins_made(resolved) if made.block is not None), None)
    if block is not None:
        assert resolved.login is not None
        as_login, as_stranger = _whoami(seen, resolved.login), _whoami(seen, REFUSED_USER)
        user = block.owed or ""
        judge_entered_as(_whoami(seen, user), user, label, "the block's user")
        _refuse_unless_known(block, IS_USER, as_login)
        wrong["the host's login inside as_user()"] = lambda: judge_entered_as(
            as_login, user, label, "c"
        )
        wrong["a third account inside as_user()"] = lambda: judge_entered_as(
            as_stranger, user, label, "c"
        )
        wrong["a third account taken for the known break"] = lambda: _refuse_unless_known(
            block, IS_USER, as_stranger
        )
    for refused in (made for made in logins_made(resolved) if made.named is not None):
        wrong |= _refused_offers(resolved, refused, seen, label)
    return wrong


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


def embedded_offers(login: LibraryLogin) -> "dict[str, Callable[[], None]]":
    """The wrong offers the judge of an embedded host's login and the bound of its filed defect
    must refuse, by name, all made here; what each must accept is checked."""
    label = cell_label(login.cell)
    honest = LoginSeen(entered=True, code=0, terminal="uart:~$ ", answered=True, escaped=True)
    judge_opened(honest, label, "an honest login")
    unbuilt = LoginSeen(
        entered=False, code=1, terminal=f"NotImplementedError: {UNBUILT_SENTENCE}\r\n"
    )
    _refuse_unless_known(login, OPENS, unbuilt)
    wrong_logins = {
        "no shell": unbuilt,
        "a shell that did not answer": dataclasses.replace(honest, answered=False),
        "a shell whose leaving failed": dataclasses.replace(honest, leave_fault="stuck"),
        "a shell whose capture could not end": dataclasses.replace(honest, end_fault="stuck"),
        "a shell that ended non-zero": dataclasses.replace(honest, code=1),
    }
    wrong_breaks = {
        "another error": dataclasses.replace(unbuilt, terminal="Connection refused\r\n"),
        "an error raised after it": dataclasses.replace(
            unbuilt, terminal=f"{unbuilt.terminal}\r\nRuntimeError: closing failed\r\n"
        ),
        "the words, from a class of that name in another module": dataclasses.replace(
            unbuilt, terminal=f"other.{unbuilt.terminal}"
        ),
        "the words, with no class named": dataclasses.replace(
            unbuilt, terminal=f"error: {UNBUILT_SENTENCE}\r\n"
        ),
        "the words in another error": dataclasses.replace(
            unbuilt, terminal=f"RuntimeError: {UNBUILT_SENTENCE}\r\n"
        ),
        "the words on a later line of another error's message": dataclasses.replace(
            unbuilt,
            terminal="Traceback (most recent call last):\r\nRuntimeError: wrapper failed\r\n"
            f"{unbuilt.terminal}",
        ),
        "a shell that did not answer": wrong_logins["a shell that did not answer"],
        "the error in another one": dataclasses.replace(
            unbuilt, terminal=f"RuntimeError: {unbuilt.terminal}"
        ),
        "the words with status 0": dataclasses.replace(unbuilt, code=0),
        "the words ended by a signal": dataclasses.replace(unbuilt, code=-15),
    }
    return {
        f"{name}, offered as an opened login": lambda seen=seen: judge_opened(seen, label, "c")
        for name, seen in wrong_logins.items()
    } | {
        f"{name}, taken for the known break": lambda seen=seen: _refuse_unless_known(
            login, OPENS, seen
        )
        for name, seen in wrong_breaks.items()
    }
