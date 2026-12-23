"""What the identity contracts share: the who-am-I command, the named handle, when one
may switch, which users a cell owes what, and the judges of an answer and a refusal.

Shared by the contracts that ask who a command, a login or a transfer ran as
(``test_frame_identity_contract.py``, ``test_identity_command_contract.py``,
``test_identity_login_contract.py``, ``test_identity_login_library_contract.py`` and
``test_identity_transfer_contract.py``),
so the stimulus, the named-handle road, what is owed and how it is judged are
decided once.

Both the command and the login halves read ``judge_owed``,
``passing_directions`` and ``whoami_command``, and ``can_name_and_hold`` (the
command half through ``has_a_user_to_ask``); the login half alone reads
``root_prompt_owed``. The command half and the frame identity contract both
read ``run_on_handle``, ``switched_handle`` and ``switches_a_handle``; the frame
identity contract alone reads ``whoami_case``. The command half alone reads
``asks_root_refusal``, ``asks_the_login``, ``has_a_user_to_ask``,
``leave_as_found``, ``reaches_only_the_login`` and ``ROOT_BY_NAME_REFUSED``.
The command half and the library login's contract both walk a leg's session to its
login (``asks_the_path``, ``ancestry_command``, ``judge_path``, ``wrong_walks``).
The command and the transfer halves both read ``judge_refusal`` and
``root_target``, and the transfer half reads ``passing_directions`` too. The transfer
half and the named user's path contract both ask a cell's legs, and read which ones
(``asked_legs``), on which of them a transfer naming no user is another account's today
(``wrong_account_legs``) and whose (``broken_road``), and how a leg is opened
(``opened_leg``); both read what a console owes a transfer for a user it refuses
(``owed_console_refusal``) and judge it (``judge_transfer_refused``); the transfer half
alone reads ``wrong_account_issue`` for one leg.
"""

import contextlib
import dataclasses
import functools
from collections.abc import AsyncIterator, Callable
from typing import Any

from otto.host.errors import ConsoleError
from otto.host.host import BaseHost
from otto.host.identity import ROOT_LOGIN
from otto.host.login_proxy import LoginProxyError
from otto.result import CommandResult
from otto.testing import OutputCase
from tests.conformance._console_safety import opens_a_single_client_console
from tests.conformance._entry import (
    ALL_LEGS,
    OWN_CREDENTIAL,
    RUN,
    is_leg,
    leg_of,
    on_console,
)
from tests.conformance._framing import clean
from tests.conformance._halves import InstrumentError, refuses
from tests.conformance._known_failure import (
    OWN_CREDENTIAL_TRANSFER_ISSUE,
    PROXIED_TRANSFER_ISSUE,
)
from tests.conformance._options import (
    NO_PASSWORD_SENTENCE,
    Answer,
    Denied,
    Got,
    Refusal,
    completed,
    described,
    honours_user,
    owed_refusal,
    proves_files,
    value_mismatch,
)
from tests.conformance._owned_files import prove_login, setup_host
from tests.conformance._resolved import ELEVATION, OWN_LOGIN, ResolvedCell, Target
from tests.conformance._sample import cell_label
from tests.conformance._transfer import opens_its_own_ssh
from tests.conformance._transferred import transfer_text


def whoami_command(resolved: ResolvedCell) -> str:
    """The vocabulary's who-am-I command; a cell an identity contract runs on has one."""
    whoami = resolved.vocabulary.whoami_command
    assert whoami is not None, (
        f"{cell_label(resolved)}: its vocabulary has no command that names the user, but an "
        f"identity contract asks who a command runs as"
    )
    return whoami


def whoami_case(resolved: ResolvedCell, user: str) -> OutputCase:
    """The vocabulary's who-am-I command, whose exact value as *user* is *user*."""
    return OutputCase(
        id=f"as {user}", command=whoami_command(resolved), writes=f"{user}\n".encode()
    )


@contextlib.asynccontextmanager
async def switched_handle(host: BaseHost, name: str, user: str) -> AsyncIterator[Any]:
    """A named handle *name* opened on *host* and switched to *user* (``switch_user``)."""
    async with host.open_session(name) as session:
        await session.switch_user(user=user)
        yield session


async def run_on_handle(session: Any, resolved: ResolvedCell, command: str) -> CommandResult:
    """*command*'s one value on the named handle *session*, judged clean of otto's frame."""
    return clean((await session.run(command)).only, resolved, command)


def switches_a_handle(resolved: ResolvedCell, host: BaseHost) -> bool:
    """Whether the named-handle road is asked: on the ``run`` item, where a handle may open.

    Not on a console that serves one client: a named handle there would be a
    second client (``tests/conformance/_console_safety.py``).
    """
    return (
        resolved.entry == RUN
        and resolved.switch_user is not None
        and honours_user(host)
        and not opens_a_single_client_console(resolved)
    )


ROOT_BY_NAME_REFUSED = Refusal(LoginProxyError, ROOT_LOGIN, (NO_PASSWORD_SENTENCE,))
"""otto's refusal of ``user="root"`` on a host that declares no password for root: ``su``
asked one and otto will not answer a credential prompt with its own probes
(:data:`~tests.conformance._options.NO_PASSWORD_SENTENCE`)."""


def asks_root_refusal(resolved: ResolvedCell) -> bool:
    """Whether the item owes ``user="root"`` refused, and asks the call after it: root is a
    target the cell cannot name."""
    return root_target(resolved) is not None and not resolved.root_by_name


def judge_owed(got: Got, owed: "Answer | Denied", label: str, what: str) -> None:
    """*got* is what *owed* says: exactly the word (behind a sudo prompt line where owed),
    or the refusal, naming the account refused."""
    refusal = owed_refusal(owed)
    if refusal is not None:
        judge_refusal(got, refusal, label, what)
        return
    assert isinstance(got, CommandResult), f"{label}: {what}: {described(got)}"
    assert completed(got), f"{label}: {what}: {described(got)}"
    why = value_mismatch(owed, got.output, got.retcode, timed_out=got.timed_out, exact=True)
    assert why is None, f"{label}: {what}: {why}"


def judge_refusal(
    got: Any,
    refusal: Refusal,
    label: str,
    what: str,
    *,
    shown: "Callable[[Any], str]" = described,
) -> None:
    """*got* is the error *refusal* names (:meth:`~tests.conformance._options.Refusal.matches`).

    *got* is a call's value or the error it raised; *shown* is how a failure
    message shows it (a command's value by default, a transfer's result where
    the caller passes its own).
    """
    assert refusal.matches(got if isinstance(got, BaseException) else None), (
        f"{label}: {what}: {shown(got)}, expected {refusal}"
    )


def root_target(resolved: ResolvedCell) -> "Target | None":
    """The cell's root target, where its login may elevate."""
    return next((t for t in resolved.targets if t.reached_by == ELEVATION), None)


def refused_on_console(resolved: ResolvedCell, target: Target) -> bool:
    """Whether otto refuses a transfer as *target* on *resolved*: on a console, for an account
    otto would sign in as, since a console carries every transfer on its one session as its
    login (``UnixHost._refuse_console_transfer``). That is a user with a login of their own,
    and root where the cell declares root's credential (``root_by_name``), which otto logs in
    with before elevating (``elevated_transfer.elevates_now``). THE ONE RULE, for ``user=``
    and for the user of an ``as_user()`` block alike."""
    if not on_console(resolved):
        return False
    if target.reached_by == ELEVATION:
        return resolved.root_by_name
    return target.reached_by == OWN_LOGIN


CONSOLE_REFUSAL_SENTENCE = (
    ": console is single-client; a transfer runs on its one session as {login!r}, "
    "so it cannot run as '{{account}}'"
)
"""otto's refusal of a transfer as another account on a console, after the host's name
(``UnixHost._refuse_console_transfer``), with the cell's login filled in."""


def console_refusal(resolved: ResolvedCell, user: str) -> Refusal:
    """What a console owes a transfer as *user*, another account than its login."""
    sentence = CONSOLE_REFUSAL_SENTENCE.format(login=resolved.login)
    return Refusal(ConsoleError, user, (sentence,))


def owed_console_refusal(resolved: ResolvedCell, target: Target) -> "Refusal | None":
    """The refusal a transfer for *target* owes on *resolved*, named with ``user=`` or by an
    ``as_user()`` block (:func:`refused_on_console`); ``None`` where it owes the transfer."""
    return console_refusal(resolved, target.user) if refused_on_console(resolved, target) else None


def judge_nothing_left(names: "list[str] | None", label: str, what: str) -> None:
    """*names*, what a refused call's destination holds after it, is empty."""
    assert names == [], f"{label}: {what} left {names}"


def judge_transfer_refused(
    verb: str,
    got: Any,
    left: "list[str] | None",
    refusal: Refusal,
    label: str,
    what: str,
) -> None:
    """otto refused the *verb* as *refusal* names, and nothing is where the files would be
    (*left*): THE ONE JUDGE of a refused transfer."""

    def shown(one: Any) -> str:
        return transfer_text(one) or f"it answered {one.status!r}"

    judge_refusal(got, refusal, label, f"{verb} {what}", shown=shown)
    judge_nothing_left(left, label, f"the refused {verb} {what}")


def asked_legs(resolved: ResolvedCell) -> "list[ResolvedCell]":
    """Each leg of *resolved* a contract asks a transfer on, in :data:`ALL_LEGS` order: one
    with a login and a setup road."""
    legs = (leg_of(resolved, name) for name in ALL_LEGS)
    return [leg for leg in legs if leg and leg.login is not None and leg.setup_login is not None]


def login_prefix(leg: ResolvedCell) -> str:
    """What begins the names of the parts *leg*'s login is asked, naming no user."""
    return f"{leg.leg}/login"


def block_prefix(user: str) -> str:
    """What begins the names of the parts asked inside ``as_user()`` for *user*."""
    return f"as-user/{user}"


def wrong_account_issue(leg: ResolvedCell) -> "int | None":
    """The filed defect that makes *leg*'s transfer naming no user run as another account
    than its login, or ``None``: on the own-credential leg, the account the transfer signs in
    as; on a path leg whose carrier opens a connection of its own, its ssh connection's or
    the one it signs in on itself (``ResolvedCell.transfer_login``), the account the leg
    connected as."""
    if leg.leg == OWN_CREDENTIAL:
        return OWN_CREDENTIAL_TRANSFER_ISSUE
    if opens_its_own_ssh(leg.cell.transfer) or leg.transfer_login not in (None, leg.login):
        return PROXIED_TRANSFER_ISSUE
    return None


WRONG_ACCOUNT_SAID = {
    PROXIED_TRANSFER_ISSUE: "the account you connected as",
    OWN_CREDENTIAL_TRANSFER_ISSUE: "the account it signs in as",
}
"""Whose a file a leg's transfer naming no user moves is, by the defect that moves it."""


def wrong_account_legs(resolved: ResolvedCell) -> "dict[int, list[ResolvedCell]]":
    """The legs of *resolved* whose transfer naming no user runs as another account than
    their login today, by the defect (:func:`wrong_account_issue`)."""
    wrong: "dict[int, list[ResolvedCell]]" = {}
    for leg in asked_legs(resolved):
        issue = wrong_account_issue(leg)
        if issue is not None:
            wrong.setdefault(issue, []).append(leg)
    return wrong


def on_the_logins(legs: "list[ResolvedCell]") -> str:
    """*legs* in an expected failure's words: "on the proxied and the chained login"."""
    return f"on the {' and the '.join(leg.leg for leg in legs)} login"


def broken_road(leg: ResolvedCell) -> str:
    """The account *leg*'s transfer naming no user would run as if it were not the login's:
    the one the transfer signs in as where that is another account, else the one the leg
    connected as."""
    assert leg.setup_login is not None
    signed_in = leg.transfer_login
    return signed_in if signed_in not in (None, leg.login) else leg.setup_login


@contextlib.asynccontextmanager
async def opened_leg(leg: ResolvedCell) -> "AsyncIterator[tuple[BaseHost, BaseHost]]":
    """*leg*'s own host, open, and the host its files are placed through, the base cell's
    login, each proved to be the account it is declared to be.

    A terminal that is another account's is no leg: one whose proxy was skipped, or that took
    the transfer's credential for its own. What its transfers would do is what the known
    defects do (:func:`wrong_account_issue`), so it is refused before any is made.

    Raises:
        OwnedFileError: the leg's terminal, or the setup road
            (:func:`~tests.conformance._owned_files.setup_host`), answered another account.
    """
    assert leg.login is not None
    async with leg.open_host() as host, setup_host(host, leg) as setup:
        await prove_login(host, leg, leg.login, "the leg's own terminal")
        yield host, setup


def asks_the_login(resolved: ResolvedCell) -> bool:
    """Whether the item asks ``login/is-user``: on a leg, and where the login is root."""
    return is_leg(resolved) or resolved.login == ROOT_LOGIN


def reaches_only_the_login(resolved: ResolvedCell) -> bool:
    """Whether the cell declares no user to reach, root included: only its login is asked."""
    return not resolved.targets


def has_a_user_to_ask(resolved: ResolvedCell) -> bool:
    """A cell with a user to reach, or a root login, that can name the user and hold a file.

    The command half's domain (the login half's adds root's prompt, owed on
    any known login that is not root): read off the cell's own facts,
    its :attr:`~ResolvedCell.targets`, its :attr:`~ResolvedCell.login`, its
    vocabulary's ``whoami_command`` and its :attr:`~ResolvedCell.remote_scratch`.
    """
    return (bool(resolved.targets) or resolved.login == ROOT_LOGIN) and can_name_and_hold(resolved)


def can_name_and_hold(resolved: ResolvedCell) -> bool:
    """Whether the cell can say which user it runs as (its vocabulary's ``whoami_command``)
    and has somewhere to put a file (its :attr:`~ResolvedCell.remote_scratch`): the
    prerequisites every identity contract asks of a cell."""
    return resolved.vocabulary.whoami_command is not None and resolved.remote_scratch is not None


async def passing_directions(wrong: "dict[str, Callable[[], Any]]") -> "list[str]":
    """The named wrong offers whose judge passed them: THE ONE TABLE a control iterates.

    Every wrong offer a control makes is a name in *wrong* and nothing else,
    so a unit test can read the whole table and make each judge lax in turn.
    """
    return [what for what, judge in wrong.items() if not await refuses(judge)]


async def leave_as_found(host: BaseHost, resolved: ResolvedCell) -> None:
    """Leave the device as the item found it, after a call that may have left a session at a
    prompt.

    A console is reset to its login prompt by otto's own reset, the one the
    ``logout`` command takes (:meth:`~otto.host.host.BaseHost.logout`), which
    closes this host's session first. It is the open host's own, not
    ``tests._fixtures.labdata.reset_console_line``: a console serves one
    client, and *host* still holds the line. Any other term closes this host's
    connections, ending the stuck session, and the host reconnects on next use
    (:meth:`~otto.host.host.BaseHost.close`).
    """
    if on_console(resolved):
        reset = await host.logout()
        assert reset.is_ok, f"{cell_label(resolved)}: the console reset failed: {reset.msg}"
        return
    await host.close()


def root_prompt_owed(resolved: ResolvedCell) -> bool:
    """Whether ``login --user root`` owes the person ``su``'s password prompt: the login is
    known and is not root, and the cell declares no password for root (``root_by_name``).

    Not read off :attr:`~ResolvedCell.targets`, which holds root only where the login may
    sudo: an interactive ``su`` asks for root's password whoever types it.
    """
    return resolved.login not in (None, ROOT_LOGIN) and not resolved.root_by_name


def asks_the_path(resolved: ResolvedCell) -> bool:
    """Whether a contract asks a leg's path: on a leg whose processes are real accounts', not
    the runner's stand-ins (:func:`~tests.conformance._options.proves_files`), and whose
    userland can walk them."""
    return (
        is_leg(resolved)
        and proves_files(resolved)
        and resolved.vocabulary.ancestry_command is not None
    )


def ancestry_command(resolved: ResolvedCell) -> str:
    """The vocabulary's ``ancestry_command``, where :func:`asks_the_path`."""
    command = resolved.vocabulary.ancestry_command
    assert command is not None, f"{cell_label(resolved)}: no ancestry command"
    return command


SESSION_ROOTS = ("sshd", "login")
"""The command the walk stops at: the daemon side of the connection, where no hop is."""


def walked_accounts(output: str) -> "list[str] | None":
    """The accounts a session's shells ran as, from the vocabulary's ``ancestry_command``:
    innermost first, up to the connection (a root-owned :data:`SESSION_ROOTS` row; one of
    that name owned by another account, a privilege-separated session's own ``sshd``, is a
    wrapper like any other), root (the ``su`` and ``sudo`` between hops) left out, each
    account once per run of it. ``None`` where the walk never reached the connection: an
    incomplete walk proves no path."""
    walked: "list[str]" = []
    for line in output.splitlines():
        fields = line.split()
        if len(fields) != 2:
            continue
        user, command = fields
        if command in SESSION_ROOTS and user == ROOT_LOGIN:
            return walked
        if command in SESSION_ROOTS:
            continue
        if user != ROOT_LOGIN and walked[-1:] != [user]:
            walked.append(user)
    return None


def judge_path(got: Got, resolved: ResolvedCell, label: str) -> None:
    """*got*, the ``ancestry_command``'s answer, walked exactly the leg's login, then each of
    its hops, innermost first, to the connection.

    Raises:
        InstrumentError: the walk did not complete with status 0, or never reached the
            connection within its bound: an observation fault, never a pass.
    """
    owed = [resolved.login, *reversed(resolved.hops)]
    ok = isinstance(got, CommandResult) and completed(got) and got.retcode == 0
    if not ok:
        raise InstrumentError(f"{label}: the walk did not answer: {described(got)}")
    assert isinstance(got, CommandResult)
    seen = walked_accounts(got.output)
    if seen is None:
        raise InstrumentError(
            f"{label}: the walk never reached the connection ({SESSION_ROOTS}): {got.output!r}"
        )
    assert seen == owed, f"{label}: the session walked {seen}, expected {owed}: {described(got)}"


def wrong_walks(
    got: CommandResult, resolved: ResolvedCell, label: str
) -> "dict[str, Callable[[], None]]":
    """The wrong offers a control makes :func:`judge_path` from *got*, an honest walk: the
    same walk with each hop's processes taken out (a product that skipped that hop; on the
    chained leg the middle account's too), the connection's own process kept so the walk
    stays complete; and the walk with the login's processes shown as another account's."""
    lines = got.output.splitlines()

    def without(hop: str) -> CommandResult:
        def kept(line: str) -> bool:
            fields = line.split()
            return fields[:1] != [hop] or fields[-1:] in [[root] for root in SESSION_ROOTS]

        return dataclasses.replace(got, output="\n".join(filter(kept, lines)))

    login = resolved.login
    assert login is not None
    swapped = dataclasses.replace(
        got,
        output="\n".join(
            f"{login}-not {line.split(None, 1)[1]}" if line.split()[:1] == [login] else line
            for line in lines
        ),
    )
    wrong: "dict[str, Callable[[], None]]" = {
        f"the walk with the hop through {hop!r} left out": functools.partial(
            judge_path, without(hop), resolved, label
        )
        for hop in resolved.hops
    }
    wrong["the walk through another account"] = lambda: judge_path(swapped, resolved, label)
    return wrong
