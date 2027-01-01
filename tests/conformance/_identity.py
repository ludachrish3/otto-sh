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
read ``run_on_handle``, ``switched_handle`` and ``takes_a_handle``; the frame
identity contract alone reads ``whoami_case``. The command half alone reads
``asks_root_refusal``, ``asks_the_login``, ``has_a_user_to_ask``,
``reaches_only_the_login`` and ``ROOT_BY_NAME_REFUSED``.
The command half and the library login's contract both walk a leg's session to its
login (``asks_the_path``, ``ancestry_command``, ``judge_path``, ``wrong_walks``).
The command and the transfer halves both read ``judge_refusal`` and
``root_target``, and the transfer half reads ``passing_directions`` too. Every contract
that asks a declared login the server refuses, or reads its home, first proves the account
is on the host (``prove_accounts``, the login halves through ``accounts_proved``), and reads
the denial owed for it off one table (``server_refusal``). The command and the transfer halves
make a refused call and the next one in one sequence (``after_refusal``), and their controls
offer the judge of the refusal, and of the next call, the same made values
(``wrong_server_refusals``, ``timed_out_follow_up``). The transfer
half and the named user's path contract both read whose a leg's transfer naming no user is
where it is another account's (``broken_road``), and how a leg
is opened (``opened_leg``); both read what a console owes a transfer for a user it refuses
(``owed_console_refusal``) and judge it (``judge_transfer_refused``). Those two and the put
placement contract make a transfer, and the plain call after one that names another user, in
one sequence (``transfer_for``).
"""

import contextlib
import dataclasses
import functools
import logging
import re
import shlex
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any

import asyncssh

from otto.host.errors import ConsoleError, HostUnreachableError
from otto.host.host import BaseHost
from otto.host.identity import ROOT_LOGIN
from otto.host.login_proxy import LoginProxyError
from otto.host.session import ExecOutput, timed_out_result
from otto.result import CommandResult
from otto.testing import OutputCase
from otto.utils import Status
from scripts.bed.hosts import read_hosts
from tests.conformance._console_safety import opens_a_single_client_console
from tests.conformance._entry import (
    closed_beside,
    is_leg,
    on_console,
)
from tests.conformance._framing import clean
from tests.conformance._halves import ACCOUNT_TEMPLATE, InstrumentError, refuses
from tests.conformance._options import (
    NAME,
    NO_PASSWORD_SENTENCE,
    QUOTED,
    REFUSED_USER,
    Answer,
    Denied,
    Got,
    Refusal,
    ServerRefusal,
    caught_refusal,
    completed,
    described,
    issue_as,
    naming_another,
    owed_refusal,
    proves_files,
    server_refused_targets,
    switch_tried,
    value_mismatch,
)
from tests.conformance._owned_files import (
    OwnedFileError,
    UnrecoveredError,
    as_root,
    placed_label,
    prove_login,
    record_unrecovered,
    setup_host,
    setup_host_alone,
)
from tests.conformance._parts import passes
from tests.conformance._resolved import (
    ELEVATION,
    OWN_LOGIN,
    PROXY,
    SERVER_REFUSED,
    STAND_IN,
    ResolvedCell,
    Target,
)
from tests.conformance._sample import cell_label
from tests.conformance._transfer import opens_its_own_ssh, signs_in_for_itself
from tests.conformance._transferred import failed_result, succeeded, transfer_call, transfer_text

_LOG = logging.getLogger(__name__)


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


def takes_a_handle(resolved: ResolvedCell) -> bool:
    """Whether a named handle can be opened on *resolved* and switched to its second user.

    Not on a console that serves one client: a named handle there would be a
    second client (``tests/conformance/_console_safety.py``).
    """
    return resolved.switch_user is not None and not opens_a_single_client_console(resolved)


ROOT_BY_NAME_REFUSED = switch_tried(ROOT_LOGIN)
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
    assert refusal.matches(got), f"{label}: {what}: {shown(got)}, expected {refusal}"


def root_target(resolved: ResolvedCell) -> "Target | None":
    """The cell's root target, where its login may elevate."""
    return next((t for t in resolved.targets if t.reached_by == ELEVATION), None)


BASE_PROVISIONER = "common test"
"""The Vagrantfile's name for the provisioner that runs ``scripts/bed/provision/base.sh``."""


IMAGE_PROVISION = "/opt/otto-bed/scripts/bed/provision"
"""Where the bed's container image holds ``scripts/bed/provision``
(``scripts/bed/image/Dockerfile``)."""


async def prove_accounts(setup: BaseHost, resolved: ResolvedCell) -> None:
    """Every account *resolved* declares as a login the server refuses is on the host, asked
    of the account database as root through *setup*. A server refuses an account it does not
    have in the same words, so without this the refusal proves nothing.

    Raises:
        OwnedFileError: one is not there; the message gives the command that provisions it.
    """
    for target in server_refused_targets(resolved):
        found = await as_root(
            setup, resolved, ACCOUNT_TEMPLATE.format(user=shlex.quote(target.user))
        )
        if found.retcode == 0:
            continue
        element = resolved.host_element
        raise OwnedFileError(
            f"{placed_label(resolved)}: the lab declares {target.user!r} on {element} and "
            f"`{found.command}` found no such account there ({described(found)}); provision it "
            f"with `vagrant provision {read_hosts()['host'][element]['name']} --provision-with "
            f'"{BASE_PROVISIONER}"` or, where the bed is containers, by running '
            f"`bash {IMAGE_PROVISION}/base.sh install {element}` as root in {element}'s "
            f"container (the image's copy of scripts/bed/provision/base.sh)"
        )


async def accounts_proved(resolved: ResolvedCell) -> None:
    """:func:`prove_accounts` on a host opened for it and closed after
    (:func:`~tests.conformance._owned_files.setup_host_alone`), for a contract whose logins
    are made in children: nothing, and no host opened, where the cell declares no login the
    server refuses. A console's line is the caller's to leave as found."""
    if not server_refused_targets(resolved):
        return
    async with setup_host_alone(resolved) as setup:
        await prove_accounts(setup, resolved)


FOLLOW_UP_S = 5.0
"""How long the call after a refusal may take to answer. Short on purpose: a healthy
follow-up is a who-am-I that answers in well under a second, and a session left at a
prompt would otherwise make every declared cell wait out the whole command timeout. No
shared short-answer deadline exists in this tree."""


def timed_out_line(timeout: float) -> str:
    """What otto owes of a call that did not answer within *timeout*; whatever it printed by
    then follows on the next lines. THE ONE SPELLING, the suite's own and not the product's,
    so a judge that reads it does not judge otto by its own words."""
    return f"Command timed out after {timeout}s"


FOLLOW_UP_TIMED_OUT = timed_out_line(FOLLOW_UP_S)
"""What otto says of the call after a refusal where it did not answer in time."""


def timed_out_follow_up(
    command: str, printed: str = "", *, timeout: float = FOLLOW_UP_S
) -> CommandResult:
    """The call after a refusal, *command*, as otto answers it where its session was left at a
    prompt and *printed* came before *timeout* ran out: THE ONE BUILDER of it, for a control to
    offer and a scripted host to answer. Built by the product, which every session's timeout
    goes through, so it is otto's own value; a judge of it reads :func:`timed_out_line`."""
    heard = ExecOutput()
    heard.feed(printed)
    return timed_out_result(cmd=command, timeout=timeout, output=heard)


NEVER_RAN_LINE = "the command never ran: its end record arrived with no BEGIN marker before it"
"""What otto says of a call whose end record came with no start before it: the whole value,
in place of whatever the call printed. Measured of the call after a refusal, in a session
left at ``su``'s password prompt; how the shell there came to run the end of the call's frame
without its start is not established. THE ONE SPELLING, the suite's own, as
:func:`timed_out_line` is; ``tests/unit/test_conformance_bed.py`` holds it to the product's
``NEVER_RAN``."""


def never_ran_result(command: str) -> CommandResult:
    """*command* as otto answers a call that never ran: THE ONE BUILDER of it, for a control
    to offer and a scripted host to answer."""
    return CommandResult(status=Status.Failed, output=NEVER_RAN_LINE, command=command, retcode=-1)


def never_ran(after: CommandResult) -> bool:
    """Whether *after* is exactly otto's answer for a call that never ran
    (:func:`never_ran_result`): it names no one. A success, or another code, with the same
    words is not that answer."""
    owed = never_ran_result(after.command)
    return (after.status, after.retcode, after.timed_out, after.output) == (
        owed.status,
        owed.retcode,
        owed.timed_out,
        owed.output,
    )


REFUSED_CASE, ANSWERS_CASE = "refused", "then-answers"
"""What ends the names of the two parts a call otto or the server refuses is asked: the
refusal, and the answer of the next call (:func:`after_refusal`)."""


@dataclasses.dataclass(frozen=True)
class AfterRefusal:
    """A refused call, and what came after it (:func:`after_refusal`)."""

    got: Any
    """What the refused call gave back: its value, or the error it raised."""

    after: CommandResult
    """The next call's who-am-I, naming no user."""

    fault: "BaseException | None"
    """Why the device could not be left as found, where that was tried and failed. Nothing
    more is asked of the device then."""


async def after_refusal(
    host: BaseHost, resolved: ResolvedCell, refuse: "Callable[[], Awaitable[Any]]", what: str
) -> AfterRefusal:
    """THE ONE SEQUENCE of a call that is refused: *refuse* makes it, *what* in a failure's
    words, a call naming no user follows, and the device is left as found
    (:func:`leave_as_found`) unless that one answered exactly the login, as the judges read it
    (:func:`judge_owed`): a refused call can leave its session at a prompt, or as someone else.

    The device is left as found on any way out, a cancellation included, so no later call and
    no later item meets that session. A fault doing so is given back for the caller, which
    reports it and asks nothing more of the device (:func:`stop_unrecovered`). Where a call
    raised instead, its error is raised, or, beside such a fault, what stops the item; a
    cancellation is always itself, and the fault beside it is logged. The cleanups around the
    call read none of this: the fault is recorded of *host* (:func:`_recovery_fault`).

    Raises:
        UnrecoveredError: a call raised, and the device could not be left as found after it.
    """
    label, owed = cell_label(resolved), Answer(resolved.login or "")
    try:
        got = await refuse()
        after = await issue_as(host, resolved, whoami_command(resolved), timeout=FOLLOW_UP_S)
    except Exception as lost:
        fault = await _recovery_fault(host, resolved)
        if fault is None:
            raise
        raise UnrecoveredError(
            f"{label}: {what} or the one after it {described(lost)}; and leaving the "
            f"device as found then failed: {fault!r}",
            record_unrecovered(host, fault),
        ) from lost
    except BaseException:
        fault = await _recovery_fault(host, resolved)
        if fault is not None:
            _LOG.error("%s: leaving the device as found failed: %r", label, fault)
        raise
    answered = passes(lambda: judge_owed(after, owed, "", ""))
    return AfterRefusal(got, after, None if answered else await _recovery_fault(host, resolved))


def stop_unrecovered(host: BaseHost, seen: AfterRefusal, label: str, what: str) -> None:
    """Fails at once where *host* could not be left as found after *what*, so nothing more
    is asked of it: as itself and never as a part, with what the call and the next one gave.

    Raises:
        UnrecoveredError: it could not. What is placed there is then removed over another
            connection, or named in this error, and never through that session
            (:func:`~tests.conformance._owned_files.owned_file`).
    """
    if seen.fault is not None:
        raise UnrecoveredError(
            f"{label}: leaving the device as found after {what} failed: {seen.fault!r}; the call "
            f"gave {seen.got!r}, and the next one {described(seen.after)}",
            record_unrecovered(host, seen.fault),
        ) from seen.fault


async def _recovery_fault(host: BaseHost, resolved: ResolvedCell) -> "BaseException | None":
    """:func:`leave_as_found`'s fault, or ``None``; never raises one, but for a cancellation
    that stopped it. Either way it is recorded of *host* that its session was not left as found
    (:func:`~tests.conformance._owned_files.record_unrecovered`), which every cleanup reads."""
    try:
        await leave_as_found(host, resolved)
    except BaseException as fault:
        record_unrecovered(host, fault)
        if not isinstance(fault, Exception):
            raise
        return fault
    return None


def judge_login_after(seen: AfterRefusal, resolved: ResolvedCell, label: str, what: str) -> None:
    """The call after *what* answered the login, so no session was left at a
    prompt or as anyone else."""
    judge_owed(
        seen.after, Answer(resolved.login or ""), label, f"a call naming no user after {what}"
    )


async def login_answers_next(
    host: BaseHost, resolved: ResolvedCell, what: str, transferred: Got
) -> None:
    """The call right after *what*, a transfer that gave *transferred*, plain and naming no
    user, answers the login: *host*'s own session is no other user's. Else the device is left
    as found, in the sequence a refused call takes (:func:`after_refusal`), and what the
    transfer said where it did not succeed is part of the failure.

    Asked of the judged host itself and outside every part, so it fails an item as itself. A
    fixture's commands cannot stand in for it: they go through a host of their own where the
    cell has one, and elevated.

    Raises:
        AssertionError: it answered another account, or nothing usable
            (:class:`~tests.conformance._owned_files.UnrecoveredError` where the device could
            not be left as found either).
    """

    async def made_already() -> Got:
        return transferred

    label = cell_label(resolved)
    seen = await after_refusal(host, resolved, made_already, what)
    stop_unrecovered(host, seen, label, what)
    if not succeeded(transferred):
        what = f"{what}, which did not transfer: {transfer_text(transferred)}"
    judge_login_after(seen, resolved, label, what)


async def transfer_for(
    host: BaseHost,
    resolved: ResolvedCell,
    verb: str,
    source: "Path | list[Path]",
    dest_dir: Path,
    *,
    user: "str | None" = None,
    block: "str | None" = None,
    refusal: "Refusal | None" = None,
    known: "Refusal | None" = None,
    making: "Callable[[], None]" = lambda: None,
) -> Any:
    """:func:`~tests.conformance._transferred.transfer_call` naming *user*, inside
    ``as_user()`` for *block* where one is given: its result, or the error it raised where that
    is of the class *refusal* names (:func:`~tests.conformance._options.caught_refusal`) or is
    *known*, what a filed defect raises instead of what is owed: THE ONE SEQUENCE of a transfer
    that may name another user or owe a refusal.

    After one that names another user, by either road, made or refused, and after any that did
    not succeed, the login's own too, the next call on *host* is asked who it is
    (:func:`login_answers_next`), before anything else is: a transfer that leaves the session
    another user's fails the item, whatever its parts are expected to do. A login the
    server refuses is the exception, whose caller makes that call in a part of its own
    (:func:`after_refusal`).

    Any other error is raised as itself, and so is one of entering or leaving the block.
    *making* is called as the transfer is made: a block that is not entered makes none. Only
    these are inside the block, since a fixture's own steps may run on this very host."""

    async def made() -> Any:
        making()
        try:
            return await transfer_call(host, verb, source, dest_dir, user)
        except Exception as error:  # noqa: BLE001 - caught_refusal raises what is not owed
            if known is not None and known.matches(error):
                return error
            return caught_refusal(error, refusal)

    if block is None:
        got = await made()
    else:
        async with host.as_user(user=block):
            got = await made()
    names_another = user is not None or block is not None
    if (names_another or not succeeded(got)) and not isinstance(refusal, ServerRefusal):
        road = "naming no user" if user is None else f"as {user}"
        if block is not None:
            road = f"inside as_user() for {block}"
        await login_answers_next(host, resolved, f"a {verb} {road}", got)
    return got


def dials_a_named_user(resolved: ResolvedCell) -> bool:
    """Whether a command of its own (``exec``, and the ones a transfer runs) with ``user=`` a
    declared login opens a connection as them: over ``ssh``. A ``telnet`` login and a console
    are typed into, so there otto becomes the user on them."""
    return resolved.cell.term == "ssh"


def _denied(user: str, denies: "type[BaseException]", said: str, shape: str) -> ServerRefusal:
    """The denial of *user* by one route: *said*, and the *shape* of the whole of it
    (:class:`ServerRefusal`)."""
    return ServerRefusal(Exception, user, (said,), denies=denies, shape=shape)


def ssh_denial(user: str) -> ServerRefusal:
    """The ssh library's denial of a login, which ends in the address it dialled."""
    said = "Permission denied for user {account} on host "
    return _denied(user, asyncssh.PermissionDenied, f"{said}{{host}}", rf"{said}\S+")


def ftp_denial(user: str) -> ServerRefusal:
    """otto's refusal where an ftp server turned a login down (``otto.host.connections``), with
    the reply code of one: ``530``. Another code, as ``421`` for a server that is not there to
    ask, is no denial."""
    said = ": ftp login refused for '{account}' "
    return _denied(user, LoginProxyError, f"{{host}}{said}(530)", rf"{NAME}{said}\(530\)")


def console_denial(user: str) -> ServerRefusal:
    """otto's refusal where a console's line went back to ``login:`` after a login was typed
    (``otto.host.console``)."""
    said = "login refused for '{account}'"
    return _denied(
        user,
        ConsoleError,
        f"{{host}}: console <server>:<port> (dial=<mode>) {said}",
        rf"{NAME}: console \S+:\S+ \(dial=\S+\) {said}",
    )


NO_SHELL_SENTENCE = (
    "shell never became ready after open — the transport connected but the shell never reached "
    "a prompt; the shell may never have started, or the login never completed "
    "(e.g. bad credentials)"
)
"""What otto says of a telnet login that led to no shell (``otto.host.session``)."""

_LOGIN_AS = "[login as '{account}']"
"""otto's own note, in that error, of the login it made: the denial owed holds it whole."""


def telnet_denial(user: str) -> ServerRefusal:
    """What a plain telnet login owes where the host turned it down: otto's word that no shell
    came, then its own bracketed note naming the user and no other, then the host's own
    ``Login incorrect``, quoted. A name in the quote is the host's word and names no one here.

    otto tells a refused login from a shell that never came on a console alone: here its error
    is a bare ``ConnectionError`` that quotes the host (``otto.host.session``). It names no
    user yet, so none it raises today is this.
    """
    quoted = rf"Seen: (?=.*Login incorrect){QUOTED}\."
    return _denied(
        user,
        ConnectionError,
        f"{NO_SHELL_SENTENCE} {_LOGIN_AS} Seen: 'Login incorrect'.",
        rf"{_literal(f'{NO_SHELL_SENTENCE} {_LOGIN_AS}')} {quoted}",
    )


def _literal(sentence: str) -> str:
    """*sentence* as a regex of itself, its ``{account}`` kept to be filled in."""
    return "{account}".join(re.escape(piece) for piece in sentence.split("{account}"))


def server_refusal(resolved: ResolvedCell, user: str, *, transfer: bool = False) -> ServerRefusal:
    """THE ONE TABLE of the denial owed for *user*, a declared login the server refuses, by how
    *resolved*'s command, login or, with *transfer*, file gets in as them:

    - a transfer on a console: otto's refusal to be anyone but its login there
      (:func:`console_refusal`);
    - an ftp transfer: the ftp server's refusal (:func:`ftp_denial`);
    - an ssh connection opened as them, the term's or the transfer's own: the ssh library's
      denial (:func:`ssh_denial`);
    - a login typed on a console (:func:`console_denial`) or over telnet
      (:func:`telnet_denial`).

    Each is raised, but by a transfer that meets it while it moves the one file
    (:func:`answers_for_its_file`).
    """
    if transfer and on_console(resolved):
        said = CONSOLE_REFUSAL_SENTENCE.format(login=resolved.login)
        return _denied(user, ConsoleError, f"{{host}}{said}", NAME + _literal(said))
    if transfer and signs_in_for_itself(resolved.cell.transfer):
        return ftp_denial(user)
    if dials_a_named_user(resolved) or (transfer and opens_its_own_ssh(resolved.cell.transfer)):
        denial = ssh_denial(user)
    else:
        denial = console_denial(user) if on_console(resolved) else telnet_denial(user)
    if not transfer:
        return denial
    return dataclasses.replace(denial, answering=answers_for_its_file(resolved.cell.transfer))


def answers_for_its_file(transfer: str) -> "frozenset[str]":
    """The verbs of *transfer* that first need the named user's connection while they move one
    file: what that raises is folded into the file's entry
    (``BaseFileTransfer.dispatch_per_file``) and the call answers a failure.

    ``nc``'s put alone. It ignores what warming up raised and asks for a port once per file;
    its get asks each file's size, and ``scp``, ``sftp`` and ``ftp`` open their connection,
    before any file is moved, so there the call raises.
    """
    return frozenset({"put"}) if transfer == "nc" else frozenset()


def wrong_server_refusals(refusal: ServerRefusal, label: str) -> "dict[str, Callable[[], None]]":
    """The judge of *refusal*, a declared login's denial by a command, or by a transfer of one
    file (:meth:`ServerRefusal.about`), on made values: the denial in the one form its call
    gives passes here, and each wrong one, the other form among them, is returned."""
    user, beside = refusal.account, Path("beside")
    asked = refusal.files[0] if refusal.files else Path("asked")
    denied = refusal.error("h")
    said = f"{asked}: {denied}"
    raised, answered = denied, failed_result(asked, said)
    honest, other = (raised, answered) if refusal.entry is None else (answered, raised)
    another = naming_another(str(denied), user)
    # As good a denial of the same user: of another host, or, over telnet, quoting other words.
    unlike = refusal.spoken("another").replace("'Login incorrect'", "'login: Login incorrect'")

    def formed(text: str) -> Any:
        """*text* in the form this call gives its denial."""
        return (
            type(denied)(text)
            if refusal.entry is None
            else failed_result(asked, f"{asked}: {text}")
        )

    def shown(got: Any) -> str:
        return described(got) if isinstance(got, CommandResult) else transfer_text(got)

    judge_refusal(honest, refusal, label, "the honest denial", shown=shown)
    su = f"h{NO_PASSWORD_SENTENCE.format(account=user)}"
    again = f"h: {user!r} asked for a password again after one was sent"
    wrong = {
        "the denial in the form of another call": other,
        "a success": CommandResult(status=Status.Success, output=user, command="c", retcode=0),
        "the denial of another account": type(denied)(another),
        "the denial of another account, on a host named for this one": dataclasses.replace(
            refusal, account=REFUSED_USER
        ).error(user),
        "the denial of another account, in the host's quoted words too": formed(
            f"{another[:-2]} {user} login: '."
        ),
        "the denial of another account, this one named beside it": formed(
            another.replace(f"'{REFUSED_USER}'", f"{REFUSED_USER}, requested '{user}'")
        ),
        "the denial, whose last words say su": formed(f"{str(denied)[:-2]} su - {user}'."),
        "the denial, whose quote has su on a line of its own": formed(
            f"{str(denied)[:-2]}\\r\\nsu - {user}\\r\\n'."
        ),
        "the denial in a longer text": formed(f"{denied} and then more"),
        "the denial after other text": formed(f"cleanup failed after {denied}"),
        "an ftp server that is not there to ask": LoginProxyError(
            f"h: ftp login refused for {user!r} (421)"
        ),
        "the denial's words in another error": RuntimeError(str(denied)),
        "the denial after a switch was tried": type(denied)(f"{denied}; becoming {user!r}"),
        "a password asked by su": LoginProxyError(su),
        "a password asked for again": LoginProxyError(again),
        "a lost host": HostUnreachableError(f"{user}: connection lost"),
        "a lost connection": ConnectionError(f"{user}: Connection lost"),
        "a refusal that names no one": ConsoleError("h: this call is refused"),
        "a command that ran and printed the denial": CommandResult(
            status=Status.Failed, output=str(denied), command="c", retcode=1
        ),
        "a transfer that says su asked a password": failed_result(asked, f"{asked}: {su}"),
        "a transfer whose file was closed to them": failed_result(
            asked, f"{asked}: /home/{user}/f: Permission denied"
        ),
        "the denial under another file's name": failed_result(beside, f"{beside}: {denied}"),
        "the denial of another file, under this one's name": failed_result(
            asked, f"{beside}: {denied}"
        ),
        "a denied file that then says sudo": failed_result(asked, f"{said}; sudo refused it"),
        "a denied file in a transfer that says another denial of them": dataclasses.replace(
            answered, msg=f"{asked}: {unlike}"
        ),
        "a denied file in a transfer that says su": dataclasses.replace(
            answered, msg=f"{said}, then su - {user}"
        ),
    }
    return {
        f"{name}, offered as the server's refusal of {user}": lambda got=got: judge_refusal(
            got, refusal, label, "c", shown=shown
        )
        for name, got in wrong.items()
    }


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


_ROLES = {
    OWN_LOGIN: "named",
    STAND_IN: "named",
    PROXY: "elevated",
    ELEVATION: "elevated",
    SERVER_REFUSED: "refused",
}
"""The role of a target, by how the cell reaches it: a login of its own, a switch, or a login
the server refuses."""


def role_of(
    resolved: ResolvedCell, user: "str | None", *, block: bool = False, second: bool = False
) -> str:
    """The role *user* has on *resolved*: THE ONE DECISION of what begins a part's name, so no
    name holds an account or a leg, which the route already says.

    ``login`` for a call naming no user (*user* ``None``), and ``block`` for the parts asked
    inside ``as_user()`` (*block*), whoever it names. Root is always ``elevated``. *second*
    adds ``-2``: a caller passes it only where two accounts of one role have a part of the same
    name.

    Raises:
        ValueError: *resolved* has no such user to reach, and it is not root.
    """
    if block:
        return "block"
    if user is None:
        return "login"
    reached = next((one.reached_by for one in resolved.targets if one.user == user), None)
    if user == ROOT_LOGIN:
        role = _ROLES[ELEVATION]
    elif reached is None:
        raise ValueError(f"{cell_label(resolved)}: {user!r} is no user this cell reaches")
    else:
        role = _ROLES[reached]
    return f"{role}-2" if second else role


def broken_road(leg: ResolvedCell) -> str:
    """The account *leg*'s transfer naming no user would run as if it were not the login's:
    the one the transfer signs in as where that is another account, else the one the leg
    connected as."""
    assert leg.setup_login is not None
    signed_in = leg.transfer_login
    return signed_in if signed_in not in (None, leg.login) else leg.setup_login


@contextlib.asynccontextmanager
async def opened_leg(leg: ResolvedCell) -> "AsyncIterator[tuple[BaseHost, BaseHost]]":
    """*leg*'s own host, open, and the host its files are placed through, as the base cell's
    login, each proved to be the account it is declared to be.

    A terminal that is another account's is no leg: one whose proxy was skipped, or that took
    the transfer's credential for its own. What its transfers would do is what the known
    defects do (``tests/conformance/expected.toml``), so it is refused before any is made.

    Raises:
        OwnedFileError: the leg's terminal, or the setup road
            (:func:`~tests.conformance._owned_files.setup_host`), answered another account.
    """
    assert leg.login is not None
    async with (
        closed_beside(leg.open_host(), cell_label(leg)) as host,
        setup_host(host, leg) as setup,
    ):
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


def merge_offers(*offers: "Mapping[str, Callable[[], Any]]") -> "dict[str, Callable[[], Any]]":
    """*offers*, a control's wrong offers of several subjects, as the one table
    :func:`passing_directions` iterates.

    Raises:
        ValueError: two hold one name, so one of the two would never be tried.
    """
    merged: "dict[str, Callable[[], Any]]" = {}
    for more in offers:
        twice = sorted(merged.keys() & more.keys())
        if twice:
            raise ValueError(f"two offers of one name, of which one would be lost: {twice}")
        merged.update(more)
    return merged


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
    got: CommandResult, resolved: ResolvedCell, judge: "Callable[[CommandResult], None]"
) -> "dict[str, Callable[[], None]]":
    """The wrong offers a control makes its item's *judge* of a walk from *got*, an honest one: the
    same walk with each hop's processes taken out (a product that skipped that hop; on the
    chained leg the middle account's too), the connection's own process kept so the walk
    stays complete; the walk with the login's processes shown as another account's; and the
    whole walk timed out, or with a failed status, which the judge reports as no answer."""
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
        f"the walk with the hop through {hop!r} left out": functools.partial(judge, without(hop))
        for hop in resolved.hops
    }
    wrong["the walk through another account"] = lambda: judge(swapped)

    def unanswered(**changed: Any) -> None:
        try:
            judge(dataclasses.replace(got, **changed))
        except InstrumentError as fault:
            raise AssertionError(str(fault)) from fault

    wrong["the walk, timed out"] = lambda: unanswered(timed_out=True)
    wrong["the walk, with a failed status"] = lambda: unanswered(retcode=1)
    return wrong
