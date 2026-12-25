"""A ``login`` lands the person in a shell that is the user it names, and only as them.

The ``login`` half of the identity contract (``test_identity_command_contract.py``
is the command half). Each login is ``otto -l <lab> host --term <term> <host id>
login``, with ``--user <user>`` where it names one, run in a child on a
pseudo-terminal (``tests/conformance/_login_capture.py``, driven by
``tests/conformance/_login_session.py``). The item makes one login per user it
asks, in the order :func:`logins_asked` gives, THE ONE TABLE of what each login
owes, read off the cell with the decisions the command half reads
(:func:`~tests.conformance._options.named_targets`,
:func:`~tests.conformance._identity.root_prompt_owed`,
:func:`~tests.conformance._options.proves_files`). Each is judged in named
parts (:class:`~tests.conformance._parts.Parts`):

- ``login/is-user``: a login naming no user lands as the cell's login; the
  vocabulary's who-am-I command typed at the prompt answers exactly that user;
- ``<user>/login/is-user``: ``--user <user>`` lands as that user, for each
  user the cell reaches by name (its second user, each proxy user) and for
  root where the cell declares root's password (``root_by_name``);
- ``<user>/login/denied``: in that login, where file permissions are real, a
  mode-600 file of the cell's login is refused to the user, and a mode-644
  file of the login's beside it is read. Both files are placed before the
  logins and removed after them, as root through the cell's setup road
  (``tests/conformance/_owned_files.py``): a console serves one client, so
  nothing is placed while a login holds it. The readable file is what makes
  a refusal count, as the read once opened up does in the command half;
- ``<user>/login/left``: a login reached by a switch typed from an account
  that is not root (a proxy user, the second user, root by name), left with
  ``exit``, reaches end of file and otto exits 0, rather than dropping to
  that account's shell; every other login is left with otto's escape. Before
  ``exit`` the last command's prompt settles; after it the item waits for the
  end of the terminal or for a live shell prompt of the cell's own shape at
  its end, whichever comes first: that prompt is the drop, and the login is
  then left with otto's escape at once;
- ``<user>/login/refused``: ``--user`` naming a login the lab declares and the
  server refuses (:func:`~tests.conformance._options.server_refused_targets`)
  is denied by that server, by name, and otto starts no ``su`` for the person to answer
  (:func:`~tests.conformance._login_seen.judge_refused_login`). otto's own refusal, before
  it dials, is not that denial. The account is first proved to be on the host;
- ``root/login/prompted``: where the login is not root and the cell declares
  no credential for root
  (:func:`~tests.conformance._identity.root_prompt_owed`, whatever the login
  may sudo), ``--user root`` puts ``su``'s password prompt in front of the
  person, read with the pattern otto recognises it by
  (``otto.host.login_proxy._SU_PROMPT``): a person is at the terminal, so a
  prompt otto has no answer for is theirs to answer. After otto's banner, the
  terminal, once quiet, ends at that prompt, unanswered: not otto's refusal,
  not a shell. The item cannot answer it, so it leaves with otto's escape,
  and the child must end.

A part a filed defect breaks fails as that part only where the login shows that
defect (:func:`surprise`): a refused login must end non-zero with no banner
and otto's refusal of that user, and a login left with ``exit`` must show the
prompt of the account its switch was typed from, the login still open.
Anything else fails the item as itself, outside the parts, so the expected
failure never absorbs it.

Every login is followed by the suite's own reset of a console's line
(:func:`leave_line_as_found`), before the next login or the files' removal,
unless its outcome is one known to leave the line free
(:func:`leaves_the_line_free`).

A login is a person's, so the cost is counted in logins: one per user asked,
and none more (a bed GNU/Linux machine makes up to five; a cell whose login is
root and reaches no one, a BusyBox device, owes only the plain login).
Bed venue only (``tests/conformance/_venue.py``, ``BED_ONLY_MODULES``): a
hermetic cell is in no lab the command line can name.
"""

import contextlib
import dataclasses
import logging
import re
import time
from collections.abc import AsyncIterator, Callable
from pathlib import Path

import pytest

from otto.host.identity import ROOT_LOGIN
from otto.host.login_proxy import _SU_PROMPT
from otto.utils import strip_escape_sequences
from tests._fixtures.labdata import reset_console_line
from tests.conformance._entry import closed_beside, is_leg, on_console, opened
from tests.conformance._identity import (
    accounts_proved,
    can_name_and_hold,
    passing_directions,
    root_prompt_owed,
    server_refusal,
    whoami_command,
)
from tests.conformance._known_failure import LEFT_LOGIN_ISSUE, LOGIN_USER_ISSUE, KnownFailure
from tests.conformance._login_capture import LoginCapture
from tests.conformance._login_seen import (
    IS_USER,
    LEFT,
    REFUSED,
    LoginSeen,
    Printer,
    RefusedLogin,
    banner_at,
    cell_prompt,
    direct_login_refusal,
    ended_or_left,
    enter_and_ask,
    judge_entered_as,
    judge_left,
    judge_refused_login,
    known_drop,
    left_anyway,
    part_name,
    passes,
    refused_undialled,
    reported_beside,
    seen_to_its_end,
    switch_targets,
    way_out_owed,
    wrong_refusals,
    wrong_ways_out,
)
from tests.conformance._login_session import (
    BANNER_LINE,
    OPEN_S,
    at_the_end,
    cli_login_cell,
    decoded,
    login_capture,
    prompt_settled,
    shown_text,
)
from tests.conformance._options import (
    REFUSED_USER,
    Answer,
    named_targets,
    proves_files,
    server_refused_targets,
)
from tests.conformance._owned_files import (
    OwnedFile,
    judge_read,
    judge_refused,
    opened_up,
    owned_file,
    read_command,
    setup_host,
)
from tests.conformance._parts import Parts, PartsFailed, parts_failed
from tests.conformance._resolved import PROXY, ResolvedCell, Target
from tests.conformance._sample import cell_label
from tests.e2e.host._pty_driver import BANNER

# The item's worst failing path, each wait at its bound.
#
# One login: the banner and prompt (OPEN_S, 60 s); three typed values (ANSWER_S,
# 30 s each); the settle before exit (ANSWER_S, 30 s); the wait after exit (END_S,
# 30 s); one quiet read past the deadline of each of the three waits that end on
# quiet (QUIET_S, 0.5 s each, 1.5 s); the fallback escape (END_S for the disconnected
# line and END_S for the child, 60 s); the capture's own exit (its 10 s grace, 30 s
# after the escape, 30 s after SIGTERM, the kill's two waits of controlling_pty.py's
# _REAP_TIMEOUT, 5 s each, and a 2 s final read, 82 s); and the console reset after
# it, whose bounded reset waits up to nine times for the console's login timeout of
# 10 s (otto.host.console, ``reset``), with the dial and login beside it: 100 s. That
# is 453.5 s a login, and the largest table on the bed's cells asks five logins:
# 2267.5 s.
#
# The files: the host and the setup road opened, each behind its connection probe (60 s,
# tests/conformance/_bed.py), 120 s; two placed, proved, opened up and removed, about
# fourteen elevated calls, and the setup road's who-am-I, each within the 30 s command
# timeout, 450 s; and the console reset after them, as after a login, 100 s: 670 s.
#
# The account check before them: the same two opened, 120 s; the who-am-I and one read of
# the account database, 60 s; and a console reset, 100 s: 280 s.
#
# 3217.5 s in all; the mark leaves a tenth over it for what no bound covers (closing the
# hosts, starting the children). A refused login ends at once and a healthy one in seconds,
# so the mark is the arithmetic, not the run.
pytestmark = [pytest.mark.asyncio, pytest.mark.conformance, pytest.mark.timeout(3600)]

_LOG = logging.getLogger(__name__)

DENIED, PROMPTED = "denied", "prompted"
"""The kinds of part only this contract judges a login in, beside the shared ``IS_USER``
and ``LEFT``; :func:`~tests.conformance._login_seen.part_name` makes each one's name."""

PASSWORD_PROMPT = at_the_end(_SU_PROMPT.encode())
"""``su``'s password prompt, as otto itself recognises it, ending what the terminal showed."""

_STANDALONE_PASSWORD = re.compile(r"(?:\A|[\r\n])" + _SU_PROMPT + r" ?\Z")
"""``su``'s password prompt alone on the last line of a text, as ``su`` prints it."""


@dataclasses.dataclass(frozen=True)
class Prompted:
    """What ``--user root`` owes where no credential for root is declared: the prompt, for
    the person to answer."""


_ITEM = "test_a_login_lands_as_the_user_it_names"

ONLY_THE_LOGIN = (
    "no user to reach from the login: only a login naming no user is made, and it lands as "
    "the login"
)
"""The observable of a cell whose table asks only the login naming no user."""

NO_FILES_READ = (
    "no login here reads a file (placing them needs sudo, which the login lacks, or no user "
    "is reached): each login lands as the user it names, and root's prompt is shown where owed"
)
"""The observable of a cell whose table asks more than one login but no file read."""


def observable_for(asked: "list[Asked]") -> "str | None":
    """The observable *asked* (:func:`logins_asked`) actually checks, where it is narrower
    than the item's own; ``None`` where the item's own holds."""
    if len(asked) == 1:
        return ONLY_THE_LOGIN
    if not files_owed(asked):
        return NO_FILES_READ
    return None


def applicable_cell(resolved: ResolvedCell) -> bool:
    """A unix host a person logs in to by the command line (``cli_login_cell``: a unix host
    over a term in ``LOGIN_TERMS``, not a console that declares ``UNESCAPED_IAC``), not
    ``hooked``, not a leg (:func:`~tests.conformance._entry.is_leg`), that can name its
    user and hold a file (``can_name_and_hold``), with a known login, whatever that login
    may sudo.

    What the cell owes is its table (:func:`logins_asked`): a root login with no one to
    reach owes only the plain login. A ``hooked`` cell's hook is the suite's own, which the
    command line never reads, so its login is the plain cell's. A leg (proxied or chained) is
    one only contracts marked ``legs(...)`` ask for; this item names its proxy users itself,
    through its table.
    """
    return (
        cli_login_cell(resolved)
        and not resolved.hooked
        and not is_leg(resolved)
        and can_name_and_hold(resolved)
        and resolved.login is not None
    )


@dataclasses.dataclass(frozen=True)
class Asked:
    """One login the item makes: who it names, and what it owes."""

    user: "str | None"
    """``--user``'s value; ``None`` for a login naming no user."""

    owed: "Answer | Prompted | RefusedLogin"
    """The who-am-I answer the login owes, the password prompt left to the person, or the
    server's denial."""

    denied: bool = False
    """Whether the file reads are asked in it (``<user>/login/denied``)."""

    switched_from: "str | None" = None
    """The account the switch to :attr:`user` is typed from, for a login reached by a
    switch; ``None`` for a login naming no user."""

    @property
    def by_exit(self) -> bool:
        """Whether it is left with ``exit`` and judged on how it ends (``<user>/login/left``):
        a login owed a shell and its way out
        (:func:`~tests.conformance._login_seen.way_out_owed`)."""
        return isinstance(self.owed, Answer) and way_out_owed(self.switched_from)

    @property
    def prefix(self) -> str:
        """The parts' name prefix: ``login`` for a login naming no user, else ``<user>/login``."""
        return "login" if self.user is None else f"{self.user}/login"


def described_login(asked: Asked) -> str:
    """*asked*'s login as a failure message names it."""
    return "a login naming no user" if asked.user is None else f"login --user {asked.user}"


def switched_from(resolved: ResolvedCell, target: Target) -> "str | None":
    """The account the switch to *target* is typed from: a proxy's ``via`` as the lab entry
    resolves it (:func:`~tests.conformance._entry.proxy_users_on`), else the cell's login."""
    return target.via if target.reached_by == PROXY else resolved.login


def logins_asked(resolved: ResolvedCell) -> "list[Asked]":
    """THE ONE TABLE of the logins the item makes on *resolved*, in order, and what each owes.

    The login naming no user, then each user reached by name
    (:func:`~tests.conformance._options.named_targets`, root among them where
    the cell declares a proxy for root), then root by its other route
    (:func:`root_route`): answered by name where the cell declares root's
    password, else left at ``su``'s password prompt. Between them, each user
    whose declared login the server refuses, whose ``--user`` is refused
    (:func:`~tests.conformance._options.server_refused_targets`). Every login reached
    by a switch from an account that is not root owes its way out with ``exit``
    (:attr:`Asked.by_exit`).
    """
    assert resolved.login is not None, f"{cell_label(resolved)}: the cell declares no login"
    asked = [Asked(None, Answer(resolved.login))]
    asked += [
        Asked(
            target.user,
            Answer(target.user),
            denied=reads_the_files(resolved, target),
            switched_from=switched_from(resolved, target),
        )
        for target in named_targets(resolved)
    ]
    asked += [Asked(target.user, RefusedLogin()) for target in server_refused_targets(resolved)]
    route = root_route(resolved)
    if route == ROOT_BY_NAME:
        asked.append(Asked(ROOT_LOGIN, Answer(ROOT_LOGIN), switched_from=resolved.login))
    elif route == ROOT_PROMPTED:
        asked.append(Asked(ROOT_LOGIN, Prompted(), switched_from=resolved.login))
    return asked


ROOT_THROUGH_PROXY, ROOT_BY_NAME, ROOT_PROMPTED = "through-proxy", "by-name", "prompted"
"""The routes to root a login cell can declare (:func:`root_route`)."""


def root_route(resolved: ResolvedCell) -> "str | None":
    """THE ONE RESOLUTION of how ``--user root`` is reached on *resolved*: through a proxy
    the cell declares for root (asked among the named users), by name where it declares
    root's password, else at ``su``'s prompt where that is owed
    (:func:`~tests.conformance._identity.root_prompt_owed`); ``None`` where the login is
    root."""
    if resolved.login == ROOT_LOGIN:
        return None
    if any(target.user == ROOT_LOGIN for target in named_targets(resolved)):
        return ROOT_THROUGH_PROXY
    if resolved.root_by_name:
        return ROOT_BY_NAME
    return ROOT_PROMPTED if root_prompt_owed(resolved) else None


def reads_the_files(resolved: ResolvedCell, target: Target) -> bool:
    """Whether *target*'s login is asked the file reads: its file permissions are real
    (:func:`~tests.conformance._options.proves_files`) and it is not root, whom a mode-600
    file does not refuse."""
    return target.user != ROOT_LOGIN and proves_files(resolved, target)


def part_kinds(asked: Asked) -> "list[str]":
    """The kinds of part *asked* is judged in, in order."""
    if isinstance(asked.owed, Prompted):
        return [PROMPTED]
    if isinstance(asked.owed, RefusedLogin):
        return [REFUSED]
    return [IS_USER, *([DENIED] if asked.denied else []), *([LEFT] if asked.by_exit else [])]


def part_names(asked: Asked) -> "list[str]":
    """The parts *asked* is judged in, in order."""
    return [part_name(asked, kind) for kind in part_kinds(asked)]


def direct_account(resolved: ResolvedCell, user: str) -> str:
    """The account *user*'s chain starts from: each proxy user's ``via`` followed to an
    account that is not a proxy user, as ``otto.host.login_proxy.resolve_chain`` walks the
    creds; *user* itself where it is reached by no proxy (a credential of its own, or none)."""
    via = {proxy.login: proxy.via for proxy in resolved.proxy_users}
    account, seen = user, {user}
    while account in via and via[account] not in seen:
        account = via[account]
        seen.add(account)
    return account


def reached_from_the_login(resolved: ResolvedCell, user: "str | None") -> bool:
    """Whether otto's ``login`` lands as *user* under the filed defect
    (:data:`~tests.conformance._known_failure.LOGIN_USER_ISSUE`): no user named, or a user
    whose chain's direct account (:func:`direct_account`) is the login, which is what
    ``otto.host.unix_host``'s ``run_login`` compares. Every other ``--user`` is refused
    before a shell opens."""
    return user is None or direct_account(resolved, user) == resolved.login


def known_refusal(resolved: ResolvedCell, user: str) -> str:
    """The whole refusal of ``--user`` *user* under the filed defect, a regex, as
    ``otto.host.unix_host`` and ``otto.host.login_proxy`` raise them: a user with a credential
    of their own, or reached from an account that is not the connection's, resolves to a
    direct login that is not the connection's; root at ``su``'s prompt
    (:func:`root_route`), with no credential at all, is an unknown login."""
    if user == ROOT_LOGIN and root_route(resolved) == ROOT_PROMPTED:
        return rf"unknown login {re.escape(repr(user))}; creds define: [^:]+"
    direct = direct_account(resolved, user)
    return direct_login_refusal(user, direct=direct, login=resolved.login or "")


def expected_item_failure(resolved: ResolvedCell, test_name: str) -> "KnownFailure | None":
    """The parts the two filed ``login`` defects break on *resolved*, as one known failure.

    Every part of a login the product refuses
    (:func:`reached_from_the_login`: root by name or at the prompt always is, and
    root through a proxy is where its chain starts from another account), and the
    ``left`` part of every login that does land
    and is left with ``exit``. A login the server refuses is among the first: otto
    refuses it before it dials, so the server is never asked. Only
    those defects' own evidence fails as these parts (:func:`surprise`).
    """
    if test_name != _ITEM or not applicable_cell(resolved):
        return None
    refused: "list[str]" = []
    left: "list[str]" = []
    for asked in logins_asked(resolved):
        if not reached_from_the_login(resolved, asked.user):
            refused += part_names(asked)
        elif asked.by_exit:
            left.append(part_name(asked, LEFT))
    if not refused and not left:
        return None
    why = []
    if refused:
        why.append(
            f"login --user is refused for a user whose chain does not start from the login, "
            f"root included, where root's prompt is owed, and a login the server refuses, "
            f"where its denial is (#{LOGIN_USER_ISSUE})"
        )
    if left:
        why.append(
            f"leaving a login reached through a proxy with exit drops to the login's shell "
            f"(#{LEFT_LOGIN_ISSUE})"
        )
    return KnownFailure(reason="; ".join(why), raises=parts_failed(*refused, *left))


@dataclasses.dataclass(frozen=True)
class Files:
    """The two files of the login's a ``denied`` part reads: one at 600, one at 644."""

    secret: OwnedFile
    readable: OwnedFile


def _seen_at_the_prompt(capture: LoginCapture, resolved: ResolvedCell) -> LoginSeen:
    """Wait for otto's banner, then for ``su``'s password prompt to settle at the end of the
    terminal; leave with otto's escape. What the terminal showed is taken once it settled,
    or when the wait ran out."""
    deadline = time.monotonic() + OPEN_S
    try:
        capture.expect(BANNER_LINE, timeout=OPEN_S)
        prompt_settled(capture, deadline, PASSWORD_PROMPT)
    except TimeoutError:
        terminal = decoded(capture.terminal)
        ending = ended_or_left(capture, resolved)
        return LoginSeen(entered=False, code=ending.code, terminal=terminal, escaped=ending.escaped)
    terminal = decoded(capture.terminal)
    ending = left_anyway(capture, resolved)
    return LoginSeen(entered=False, code=ending.code, terminal=terminal, escaped=True, settled=True)


def log_in(
    capture: LoginCapture, resolved: ResolvedCell, asked: Asked, files: "Files | None"
) -> LoginSeen:
    """Make *asked*'s login on *capture* (already started) and see what it shows.

    One that owes a shell is asked who it is, then reads *files* where *asked* says, then
    is left (:func:`~tests.conformance._login_seen.enter_and_ask`). One owed a refusal is
    waited on as one owed a shell, with nothing to type: a refusal ends it at once.
    """
    if isinstance(asked.owed, Prompted):
        return _seen_at_the_prompt(capture, resolved)
    if isinstance(asked.owed, RefusedLogin):
        return enter_and_ask(capture, resolved, {}, by_exit=False)
    typed = {"whoami": whoami_command(resolved)}
    if asked.denied:
        assert files is not None, f"{cell_label(resolved)}: no files were placed to read"
        words = resolved.vocabulary
        typed["refused_read"] = read_command(words, files.secret.path)
        typed["allowed_read"] = read_command(words, files.readable.path)
    return enter_and_ask(capture, resolved, typed, by_exit=asked.by_exit)


def refused_before_dial(resolved: ResolvedCell, asked: Asked, seen: LoginSeen) -> bool:
    """Whether *seen* is *asked*, a login naming a user, refused by otto before it dialled
    (:func:`~tests.conformance._login_seen.refused_undialled`), in the words of the filed
    defect (:func:`known_refusal`). ``otto.host.unix_host`` raises it, and ``resolve_chain``
    its unknown login, before any connection is opened for the login."""
    return asked.user is not None and refused_undialled(
        seen, known_refusal(resolved, asked.user), by=Printer.COMMAND_LINE
    )


def leaves_the_line_free(resolved: ResolvedCell, asked: Asked, seen: LoginSeen) -> bool:
    """THE ONE LIST of the logins after which the line is not reset
    (:func:`leave_line_as_found`): a login otto refused before it dialled
    (:func:`refused_before_dial`), and any login not on a console, which holds no line once
    its child has ended. A console login that may have dialled is always reset: no status
    it ended with shows the line is back at its login prompt."""
    return refused_before_dial(resolved, asked, seen) or not on_console(resolved)


def judge_denied(seen: LoginSeen, files: Files, label: str, what: str) -> None:
    """The login was refused the mode-600 file and read the mode-644 one beside it."""
    unread = f"{label}: {what}: the files were not read; the terminal showed {seen.terminal!r}"
    assert seen.refused_read is not None, unread
    assert seen.allowed_read is not None, unread
    judge_refused(seen.refused_read, files.secret, label, f"{what}, at mode 600")
    judge_read(seen.allowed_read, files.readable, label, f"{what}, at mode 644")


def judge_prompted(seen: LoginSeen, label: str, what: str) -> None:
    """``su``'s password prompt for root settled, unanswered, at the end of the terminal,
    after otto's banner; and the child ended once the person left.

    What binds the prompt to the switch: the connection's own password
    challenge (``user@host's password: ``) comes before otto's banner, which
    is printed once the connection is authenticated; a password prompt after
    the banner can only come from the shell the person was handed. It must
    stand alone on its line, as ``su`` prints it, so a challenge naming an
    account is not it; and where the transcript names the switch's target
    (:func:`switch_targets`), that target is root.
    """
    start = banner_at(seen.terminal)
    assert start >= 0, f"{label}: {what}: otto's banner never showed: {shown_text(seen.terminal)}"
    assert seen.settled, (
        f"{label}: {what}: no password prompt settled at the end of the terminal: "
        f"{shown_text(seen.terminal)}"
    )
    assert _STANDALONE_PASSWORD.search(strip_escape_sequences(seen.terminal[start:])), (
        f"{label}: {what}: the terminal did not end at an unanswered password prompt alone "
        f"on its line after otto's banner: {shown_text(seen.terminal)}"
    )
    targets = switch_targets(seen.terminal)
    assert all(target == ROOT_LOGIN for target in targets), (
        f"{label}: {what}: the switch asking for a password was to {targets}, not root: "
        f"{shown_text(seen.terminal)}"
    )
    assert seen.code is not None, f"{label}: {what}: the login did not end once left"
    assert seen.end_fault is None, f"{label}: {what}: the login did not end: {seen.end_fault}"


def part_judges(
    resolved: ResolvedCell, asked: Asked, seen: LoginSeen, files: "Files | None"
) -> "dict[str, Callable[[], None]]":
    """THE ONE MAP of *asked*'s parts (:func:`part_kinds`) to their judges on *seen*."""
    label = cell_label(resolved)
    what = described_login(asked)
    judges: "dict[str, Callable[[], None]]" = {
        IS_USER: lambda: judge_entered_as(seen, getattr(asked.owed, "word", ""), label, what),
        DENIED: lambda: judge_denied(seen, files, label, what),  # type: ignore[arg-type]
        LEFT: lambda: judge_left(resolved, seen, label, what),
        PROMPTED: lambda: judge_prompted(seen, label, what),
        REFUSED: lambda: judge_refused_login(
            seen,
            server_refusal(resolved, asked.user or ""),
            label,
            what,
            by=Printer.COMMAND_LINE,
        ),
    }
    return {kind: judges[kind] for kind in part_kinds(asked)}


def surprise(
    resolved: ResolvedCell, asked: Asked, seen: LoginSeen, files: "Files | None"
) -> "str | None":
    """Why *seen* is not what its parts are expected to fail by, or ``None``.

    For a login refused under :data:`~tests.conformance._known_failure.LOGIN_USER_ISSUE`,
    the defect is positively :func:`refused_before_dial`; every one of the
    login's parts passing (:func:`part_judges`) is the defect fixed, which the
    strict expected failure reports, and so is every part but ``left`` passing
    where ``left`` fails by the other defect. For
    :data:`~tests.conformance._known_failure.LEFT_LOGIN_ISSUE` the defect is
    positively :func:`known_drop`. Anything else is a surprise. A console line left
    unreset after the login is not read here: :func:`reset_line` hands it to the same
    collector, so both are reported.
    """
    label = cell_label(resolved)
    what = described_login(asked)
    judges = part_judges(resolved, asked, seen, files)
    failed = [kind for kind, judge in judges.items() if not passes(judge)]
    if not reached_from_the_login(resolved, asked.user):
        assert asked.user is not None
        if not failed or refused_before_dial(resolved, asked, seen):
            return None
        if failed == [LEFT] and known_drop(resolved, asked.switched_from, seen):
            return None
        return (
            f"{label}: {what} is neither otto's known refusal, all it says "
            f"/{known_refusal(resolved, asked.user)}/, nor whole (failed {failed}, status "
            f"{seen.code}): {shown_text(seen.terminal)}"
        )
    if LEFT not in failed or known_drop(resolved, asked.switched_from, seen):
        return None
    return (
        f"{label}: {what}: after exit {seen.left!r} is not a drop to {asked.switched_from}'s shell"
    )


def judge_into(
    part: "Callable[[str], contextlib.AbstractContextManager[None]]",
    resolved: ResolvedCell,
    asked: Asked,
    seen: LoginSeen,
    files: "Files | None",
) -> None:
    """Judge *seen* in each of *asked*'s parts (:func:`part_judges`, named by :func:`part_name`)."""
    for kind, judge in part_judges(resolved, asked, seen, files).items():
        with part(part_name(asked, kind)):
            judge()


async def leave_line_as_found(resolved: ResolvedCell) -> None:
    """Bring a console's line back to its login prompt, wherever it stands, by the test trees'
    one unprobed reset (:func:`~tests._fixtures.labdata.reset_console_line`): a probed host
    logs in first, which a line still at a shell refuses. Any other term holds nothing once
    the child has ended."""
    if not on_console(resolved):
        return
    reset = await reset_console_line(resolved.cell.element)
    assert reset.is_ok, f"{cell_label(resolved)}: the console reset failed: {reset.msg}"


def files_owed(asked: "list[Asked]") -> bool:
    """Whether any login in *asked* reads the files, so they are placed."""
    return any(login.denied for login in asked)


async def check_accounts(resolved: ResolvedCell, found: "list[str]") -> None:
    """:func:`~tests.conformance._identity.accounts_proved`, asked before the logins, and a
    console's line then left as found (:func:`reset_line`) where a host was opened to ask."""
    if not server_refused_targets(resolved):
        return
    ended = False
    try:
        await accounts_proved(resolved)
        ended = True
    finally:
        await reset_line(resolved, found, after="the account check", ended=ended)


async def reset_line(
    resolved: ResolvedCell, found: "list[str]", *, after: str, ended: bool
) -> None:
    """Reset a console's line (:func:`leave_line_as_found`) after *after* (a login, or the file
    cleanup), and THE ONE PLACE its failure goes: into *found*, the collector the item and the
    control both finish through (:func:`finish`), where the block before it *ended* without
    raising; else logged beside the failure already propagating, which stays the one raised
    (as ``tests/conformance/_owned_files.py`` reports a removal). Never raises."""
    try:
        await leave_line_as_found(resolved)
    except Exception as failed:  # noqa: BLE001 - a cleanup reports, it does not raise here
        fault = f"{cell_label(resolved)}: after {after}, the console line was not reset: {failed}"
        if ended:
            found.append(fault)
        else:
            _LOG.error("after a failure: %s", fault)


@contextlib.asynccontextmanager
async def placed_files(
    resolved: ResolvedCell, scratch: Path, wanted: bool, found: "list[str]"
) -> "AsyncIterator[Files | None]":
    """The two files of the login's, placed and proved before the logins and removed after,
    or nothing, and no host opened, where no login reads them.

    The judged host's own connections are closed once they are placed, so a
    console's one line is free for the logins; the host reconnects to remove them.
    Whatever happened, placement failed or the removal's own logout did not take, a
    console's line is then reset to its login prompt, its failure going where
    :func:`reset_line` puts it (*found*, or logged beside a failure).
    """
    if not wanted:
        yield None
        return
    assert resolved.login is not None
    ended = False
    try:
        async with (
            closed_beside(opened(resolved), cell_label(resolved)) as host,
            setup_host(host, resolved) as setup,
            owned_file(setup, resolved, scratch, owner=resolved.login) as secret,
            owned_file(setup, resolved, scratch, owner=resolved.login) as readable,
        ):
            await opened_up(setup, resolved, readable)
            await setup.close()
            await host.close()
            yield Files(secret=secret, readable=readable)
        ended = True
    finally:
        await reset_line(resolved, found, after="the file cleanup", ended=ended)


async def see_login(
    resolved: ResolvedCell,
    directory: Path,
    asked: Asked,
    files: "Files | None",
    found: "list[str]",
) -> LoginSeen:
    """*asked*'s login, made in a capture of its own under *directory*, the whole of its life.

    The login is seen to its end (:func:`~tests.conformance._login_seen.seen_to_its_end`).
    Once the capture has closed, the line is left as found (:func:`leave_line_as_found`)
    unless the login's outcome is one known to leave it free
    (:func:`leaves_the_line_free`), and always when the capture's block did not end
    cleanly; a failed reset goes where :func:`reset_line` puts it (*found*, or logged
    beside the failure raised).
    """
    capture = await login_capture(resolved, directory, plant=False, user=asked.user)
    seen: "LoginSeen | None" = None
    ended = False
    try:
        seen = seen_to_its_end(capture, lambda: log_in(capture, resolved, asked, files))
        ended = True
    finally:
        if not ended or seen is None or not leaves_the_line_free(resolved, asked, seen):
            await reset_line(resolved, found, after=described_login(asked), ended=ended)
    assert seen is not None
    return seen


def finish(parts: "Parts | None", found: "list[str]") -> None:
    """Raise the item's or the control's failure, if any: the parts that failed, or, where
    anything was found beside them (a login that was not its filed defect, a console line
    left unreset, a judge that passed a wrong offer), a plain failure naming it beside them,
    which no expected failure absorbs."""
    body: "PartsFailed | None" = None
    if parts is not None:
        try:
            parts.finish()
        except PartsFailed as failed:
            body = failed
    if found:
        beside = f"\n{body}" if body is not None else ""
        raise AssertionError("\n".join(found) + beside)
    if body is not None:
        raise body


@pytest.mark.entries("login")
@pytest.mark.observable(
    "for each login a person can make on the host -- naming no user, and with --user for "
    "each user the host reaches by name and for root where the host declares root's "
    "password -- the who-am-I command typed at its prompt answers exactly that user, and "
    "where file permissions are real a mode-600 file of the login's is refused beside a "
    "mode-644 one it reads; a login reached by a switch from a login that is not root "
    "ends when it is left with exit; --user naming a declared login the server refuses is "
    "denied by that server, by name, and no switch is started; where the host declares no "
    "credential for root, "
    "--user root shows the switch's password prompt for the person to answer"
)
async def test_a_login_lands_as_the_user_it_names(
    resolved_cell: ResolvedCell,
    remote_scratch: Path,
    tmp_path: Path,
    note_observable: "Callable[[str], None]",
) -> None:
    """Each login lands as the user it names, and only as them; a part each."""
    resolved = resolved_cell
    parts = Parts(cell_label(resolved))
    found: "list[str]" = []
    asked = logins_asked(resolved)
    narrowed = observable_for(asked)
    if narrowed is not None:
        note_observable(narrowed)
    with reported_beside(found, parts):
        await check_accounts(resolved, found)
        async with placed_files(resolved, remote_scratch, files_owed(asked), found) as files:
            for index, login in enumerate(asked):
                directory = tmp_path / f"login-{index}"
                seen = await see_login(resolved, directory, login, files, found)
                judge_into(parts.part, resolved, login, seen, files)
                unexpected = surprise(resolved, login, seen, files)
                if unexpected is not None:
                    found.append(unexpected)
    finish(parts, found)


# ==========================================================================
# POSITIVE CONTROL -- proof that this observable CAN GO RED on this cell
# ==========================================================================


@pytest.mark.entries("login")
@pytest.mark.positive_control("identity-login")
async def test_control_a_wrong_user_a_readable_file_or_an_open_shell_is_refused(
    resolved_cell: ResolvedCell,
    remote_scratch: Path,
    tmp_path: Path,
    note_observable: "Callable[[str], None]",
) -> None:
    """Each judge the item uses passes an honest login and refuses a wrong one.

    One login naming no user: the who-am-I judge passes its answer and
    refuses it as another user's. Where the item reads files it reads the
    two files too: the read judge passes both its reads, since the login
    owns both files, and the denial judge refuses them as a denial. Where a
    named login lands (:func:`control_reader`), that user reads the two
    files as well: the denial judge passes their refused read and refuses
    their readable one, and the read judge refuses the refusal. Where none
    lands, no honest denied read is made, and the note says so. The prompt
    and way-out judges are offered the states a real login can end in
    (:func:`_control_offered`). No product is patched.
    """
    resolved = resolved_cell
    label = cell_label(resolved)
    assert resolved.login is not None
    login = resolved.login
    files_read = files_owed(logins_asked(resolved))
    reader = control_reader(resolved) if files_read else None
    if files_read and reader is None:
        note_observable(NO_HONEST_DENIAL)
    owner_asked = Asked(None, Answer(login), denied=files_read)
    found: "list[str]" = []
    with reported_beside(found):
        passed = await _control_body(
            resolved, remote_scratch, tmp_path, owner_asked, files_read, login, reader, found
        )
    if passed:
        found.append(f"{label}: the judges passed {passed}")
    finish(None, found)


async def _control_body(
    resolved: ResolvedCell,
    remote_scratch: Path,
    tmp_path: Path,
    owner_asked: Asked,
    files_read: bool,
    login: str,
    reader: "str | None",
    found: "list[str]",
) -> "list[str]":
    """The control's logins and judges (see its docstring); the wrong offers its judges
    passed. A console reset's failure goes into *found* (:func:`reset_line`)."""
    label = cell_label(resolved)
    async with placed_files(resolved, remote_scratch, files_read, found) as f:
        seen = await see_login(resolved, tmp_path / "login", owner_asked, f, found)
        judge_entered_as(seen, login, label, "the honest login")
        wrong: "dict[str, Callable[[], None]]" = {
            "another user's who-am-I": lambda: judge_entered_as(seen, REFUSED_USER, label, "c"),
            "an opened shell offered as the prompt": lambda: judge_prompted(seen, label, "c"),
        }
        if f is not None:
            files = f
            assert seen.refused_read is not None
            assert seen.allowed_read is not None
            judge_read(seen.refused_read, files.secret, label, "the owner's read at mode 600")
            judge_read(seen.allowed_read, files.readable, label, "the owner's read at mode 644")
            wrong["the owner's read offered as refused"] = lambda: judge_denied(
                seen, files, label, "c"
            )
        if f is not None and reader is not None:
            other = await see_login(
                resolved, tmp_path / "reader", reader_asked(resolved, reader), f, found
            )
            judge_entered_as(other, reader, label, "the honest reader")
            judge_denied(other, f, label, "the honest reads")
            assert other.allowed_read is not None
            assert other.refused_read is not None
            allowed, refused = other.allowed_read, other.refused_read
            wrong["a readable file offered as refused"] = lambda: judge_refused(
                allowed, files.readable, label, "c"
            )
            wrong["a refusal offered as a read"] = lambda: judge_read(
                refused, files.secret, label, "c"
            )
    wrong |= _control_offered(resolved, seen)
    return await passing_directions(wrong)


def reader_asked(resolved: ResolvedCell, reader: str) -> Asked:
    """*reader*'s login as the item makes it (:func:`logins_asked`), so the control enters and
    leaves it the same way: a login reached by a switch is left with ``exit`` first.

    One EOF ends one shell: a switched login left with otto's escape alone
    ends the switched shell and leaves a console's line at the login's own
    shell, logged in.
    """
    return next(asked for asked in logins_asked(resolved) if asked.user == reader)


NO_HONEST_DENIAL = (
    "no named login works on this host, so no honest denied read is made: the denial "
    "judge is shown only refusing the owner's own read"
)
"""The control's note where :func:`control_reader` finds no one."""


def control_reader(resolved: ResolvedCell) -> "str | None":
    """The user whose login the control's honest denied read is made through: the first named
    user, not the owner, whose login lands (:func:`reached_from_the_login`) and is asked the
    file reads (:func:`reads_the_files`, so never root); ``None`` where there is none."""
    return next(
        (
            target.user
            for target in named_targets(resolved)
            if target.user != resolved.login
            and reads_the_files(resolved, target)
            and reached_from_the_login(resolved, target.user)
        ),
        None,
    )


#: otto's banner line, as a login prints it once the bridge has opened.
_BANNER = f"{BANNER.decode()} host (ssh). Press Ctrl+] to disconnect.\r\n"


def _control_offered(resolved: ResolvedCell, seen: LoginSeen) -> "dict[str, Callable[[], None]]":
    """The prompt and way-out judges on the states a login can end in: the honest ones pass,
    and the wrong ones, one reaching each assertion of :func:`judge_prompted`, and those of
    the way out (:func:`~tests.conformance._login_seen.wrong_ways_out`) and of a refused login
    (:func:`~tests.conformance._login_seen.wrong_refusals`), are returned. The
    one whose capture could not end is a judge proof only: that fault is the suite's own
    capture's, not a state the product produces."""
    label = cell_label(resolved)
    login = resolved.login or ""
    prompted = dataclasses.replace(
        seen,
        entered=False,
        code=0,
        terminal=f"[otto] proxying to root...\r\n{_BANNER}Password: ",
        settled=True,
    )
    judge_prompted(prompted, label, "the honest prompt")
    refused = dataclasses.replace(
        prompted,
        code=1,
        settled=False,
        terminal=f"Error: {label}: unknown login {ROOT_LOGIN!r}; creds define: x\r\n",
    )
    challenge = dataclasses.replace(prompted, terminal=f"{login}@host's password: ")
    unsettled = dataclasses.replace(prompted, settled=False)
    answered = dataclasses.replace(prompted, terminal=f"{_BANNER}Password: wrong\r\n")
    unended = dataclasses.replace(prompted, code=None)
    stuck = dataclasses.replace(prompted, end_fault="the child had not ended after 10.0s")
    to_another = dataclasses.replace(
        prompted,
        terminal=f"{_BANNER}{cell_prompt(resolved, login)}su - {REFUSED_USER}\r\nPassword: ",
    )
    challenged = dataclasses.replace(prompted, terminal=f"{_BANNER}{login}@host's password: ")
    refusals: "dict[str, Callable[[], None]]" = {}
    for target in server_refused_targets(resolved):
        refusals |= wrong_refusals(
            seen, server_refusal(resolved, target.user), label, by=Printer.COMMAND_LINE
        )
    return (
        refusals
        | {
            "otto's refusal offered as the prompt": lambda: judge_prompted(refused, label, "c"),
            "the connection's own password challenge": lambda: judge_prompted(
                challenge, label, "c"
            ),
            "a prompt that never settled": lambda: judge_prompted(unsettled, label, "c"),
            "an answered prompt": lambda: judge_prompted(answered, label, "c"),
            "a prompt whose login did not end once left": lambda: judge_prompted(
                unended, label, "c"
            ),
            "a prompt whose capture could not end": lambda: judge_prompted(stuck, label, "c"),
            "su's prompt for another account": lambda: judge_prompted(to_another, label, "c"),
            "a connection's challenge after the banner": lambda: judge_prompted(
                challenged, label, "c"
            ),
        }
        | wrong_ways_out(resolved, seen, login)
    )
