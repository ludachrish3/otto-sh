"""A command sent as a user runs as that user, and only as them.

For each user a cell can reach (:attr:`~tests.conformance._resolved.ResolvedCell.targets`)
and each road that reaches them -- ``user=``, an ``as_user()`` scope, and on
the ``run`` item a named handle after ``switch_user`` -- the item asks two
things, each a named part (:class:`~tests.conformance._parts.Parts`):

- ``<user>/<road>/is-user``: the vocabulary's who-am-I command answers
  exactly that user;
- ``<user>/<road>/denied``: a mode-600 file of the cell's login is refused
  to that user through that road, and the same read gives its token exactly
  once the file is made readable (:func:`~tests.conformance._owned_files.opened_up`).
  A refusal counts only beside that read, so a file that was never there, or
  a call that never ran, is not a denial. Where a user is reached through a
  proxy typed from an account other than the login, ``denied-via`` asks the
  same of a file that account owns.

Root, reached by elevating a login that may sudo, is asked by ``sudo=True``
(``root/sudo/is-user``) and reads a file only root may read that way
(``root/sudo/reaches``); the login is shown that file refused first, outside
every part. By name, root is asked the same (``root/user/is-user``,
``root/user/reaches``) where the cell can answer ``user="root"``
(:attr:`~tests.conformance._resolved.ResolvedCell.root_by_name`); where it
declares no password for root, otto refuses the call by design
(``root/user/refused``, :data:`ROOT_BY_NAME_REFUSED`), and a call naming no
user must then answer the login (``root/user/then-answers``). On the bed
that refusal leaves the session it ran on at ``su``'s prompt: the ``run``
session, and on a console, whose ``exec`` shares the one line, the ``exec``
one too (:func:`refusal_leaves_the_session_at_the_prompt`). So the refusal
and its follow-up are the item's LAST calls, after every file is removed,
and where the session is left at the prompt the device is then left as
found (:func:`leave_as_found`). A follow-up that answers as anyone but the
login, or that timed out having printed a line that is exactly root or a user
the cell declares, fails as itself, never as that part
(:func:`judge_follow_up_user`); what else a session left at a prompt prints is
not judged. A fault leaving the device as
found is reported beside the item's own failure, and fails the item only
when nothing else did. A second user is also asked with ``sudo=True`` and
their name: ``<user>/sudo/is-root`` (root, with the second user as
``SUDO_USER``) where sudo lets them, ``<user>/sudo/refused`` where it does
not. A login that may not sudo is asked ``login/sudo/refused``. A refusal
counts only where it names the account refused
(:class:`~tests.conformance._options.Refusal`).

A leg, and a cell whose login is root, are asked a call naming no user
(``login/is-user``); on a leg a file of the base cell's login is refused to
it (``login/denied``), the proof that the proxy's hop ran, and on the chained
leg a file of the account between them too (``login/denied-middle``), the
proof of the second hop.

Every file is placed, proved and removed as root through the cell's setup
road (``tests/conformance/_owned_files.py``), outside every part: no fixture
call passes ``user=``. On a base cell the fixture elevates with the login's
own ``sudo=True``; if that does not reach root, root's read of the file
fails as a fixture fault, before any part is judged.

ON THE RUNNER, IDENTITY ONLY. A cell that runs on the runner reaches its
second user and root through stand-in ``su`` and ``sudo`` scripts, which
change only what ``id`` reports; so does a stand-in login or second user. No
file permission and no ``SUDO_USER`` is proved there: only the identity
parts are asked, ``is-user`` and ``<user>/sudo/is-root`` by the who-am-I
command (:func:`proves_files`).

A product error a road raises is returned by :func:`ask` for the part to
judge when it is of the class the part owes, whatever it says
(:func:`~tests.conformance._options.caught_refusal`); an error of any other
class propagates as itself.

The domain is the cells with a user to reach, or whose login is root, that
can name the user and have somewhere to put a file (:func:`applicable_cell`).

Not to be confused with :mod:`otto.testing.conformance`, which asserts that
pluggable backend interfaces conform. This tree is about host contracts.
"""

import contextlib
import dataclasses
import functools
import logging
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import pytest

from otto.host.host import BaseHost
from otto.host.identity import ROOT_LOGIN
from otto.host.login_proxy import LoginProxyError
from otto.result import CommandResult, Status
from tests.conformance._bed import BED_UNIX
from tests.conformance._entry import RUN, is_leg, on_console, opened
from tests.conformance._halves import InstrumentError
from tests.conformance._identity import (
    ROOT_BY_NAME_REFUSED,
    asks_root_refusal,
    asks_the_login,
    has_a_user_to_ask,
    judge_owed,
    judge_refusal,
    leave_as_found,
    passing_directions,
    reaches_only_the_login,
    root_target,
    run_on_handle,
    switched_handle,
    switches_a_handle,
    whoami_command,
)
from tests.conformance._known_failure import ROOT_REFUSAL_ISSUE, KnownFailure
from tests.conformance._options import (
    AS_USER_ROAD,
    NAMED_ROADS,
    REFUSED_USER,
    USER_ROAD,
    Answer,
    Denied,
    Got,
    Refusal,
    caught_refusal,
    completed,
    described,
    forget_sudo_timestamp,
    fresh_token,
    honours_sudo,
    honours_user,
    issue_as,
    login_elevation_owed,
    named_targets,
    naming_another,
    owed_refusal,
    proves_files,
    second_user_target,
    target_elevation_owed,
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
from tests.conformance._resolved import (
    PROXY,
    ResolvedCell,
    Target,
)
from tests.conformance._sample import cell_label

pytestmark = [pytest.mark.asyncio, pytest.mark.conformance]

_LOG = logging.getLogger(__name__)

USER, AS_USER, HANDLE, NONE, SUDO = USER_ROAD, AS_USER_ROAD, "handle", "none", "sudo"
"""The roads: ``user=``, an ``as_user()`` scope, a named handle after ``switch_user``, a
call naming no user, and ``sudo=True``."""

SESSION_NAME = "otto-cf-identity"
"""The name the item opens the named handle it switches under."""

SUDO_PROBE = "sh -c 'echo \"$(id -un) ${SUDO_USER-}\"'"
"""Prints the effective user and ``SUDO_USER`` on one line, as one word to an elevated call."""

_ITEM = "test_a_command_runs_as_the_user_it_names"

REFUSED, THEN_ANSWERS = "root/user/refused", "root/user/then-answers"
"""The parts asked where the cell cannot answer ``user="root"``."""

FOLLOW_UP_S = 5.0
"""How long the call after the refusal may take to answer. Short on purpose: a healthy
follow-up is a who-am-I that answers in well under a second, and a session left at a
prompt would otherwise make every declared cell wait out the whole command timeout. No
shared short-answer deadline exists in this tree."""


def expected_item_failure(resolved: ResolvedCell, test_name: str) -> "KnownFailure | None":
    """On a bed unix cell whose session the refusal leaves at ``su``'s prompt, the next call
    times out."""
    if (
        test_name == _ITEM
        and resolved.kind == BED_UNIX
        and asks_root_refusal(resolved)
        and refusal_leaves_the_session_at_the_prompt(resolved)
    ):
        return KnownFailure(
            reason=(
                "after otto refuses user='root', the session it ran on is left at su's "
                f"password prompt and the next call times out (#{ROOT_REFUSAL_ISSUE})"
            ),
            raises=parts_failed(THEN_ANSWERS),
        )
    return None


def refusal_leaves_the_session_at_the_prompt(resolved: ResolvedCell) -> bool:
    """Whether the refused ``user="root"`` leaves this entry's session at ``su``'s prompt.

    THE ONE PREDICATE for both the recovery and the declared failure. ``run``:
    measured on ssh, telnet and console. ``exec``: on a console only, whose
    ``exec`` shares the one line with ``run``; ssh and telnet ``exec`` were
    measured answering the next call.
    """
    return resolved.entry == RUN or on_console(resolved)


def applicable_cell(resolved: ResolvedCell) -> bool:
    """A cell with a user to reach, or a root login, that can name the user and hold a file.

    Read off the cell's own facts by
    :func:`~tests.conformance._identity.has_a_user_to_ask`: its ``targets``,
    whether its login is ``ROOT_LOGIN``, its vocabulary's ``whoami_command``
    and its ``remote_scratch``.
    """
    return has_a_user_to_ask(resolved)


@dataclasses.dataclass(frozen=True)
class Road:
    """One way of sending a command: who it names, and how."""

    name: str
    """:data:`USER`, :data:`AS_USER`, :data:`HANDLE`, :data:`NONE` or :data:`SUDO`."""

    user: "str | None" = None
    """The user it names; ``None`` for a call naming none."""

    sudo: bool = False
    """Whether the call passes ``sudo=True``."""


async def ask(
    host: BaseHost,
    resolved: ResolvedCell,
    road: Road,
    command: str,
    *,
    session: Any = None,
    owed_error: "Refusal | None" = None,
    timeout: "float | None" = None,
) -> Got:
    """*command*'s value through *road*, or the error it raised where a part owes that error.

    *owed_error* is a refusal the part owes (``sudo=True`` refused on
    ``exec``, ``user="root"`` with no password declared). An error of its
    class is answered for the part's judge, which reads the account and the
    words; an error of any other class is raised as itself. Dispatched by
    :func:`~tests.conformance._options.issue_as`, as the options arms are.
    """
    try:
        if road.name == HANDLE:
            return await run_on_handle(session, resolved, command)
        kwargs: "dict[str, Any]" = {}
        if road.user is not None and road.name != AS_USER:
            kwargs["user"] = road.user
        if road.sudo:
            kwargs["sudo"] = True
        if timeout is not None:
            kwargs["timeout"] = timeout
        if road.name == AS_USER:
            # A fixture fault, never a plain command: an as_user() road names its user.
            assert road.user is not None, f"{cell_label(resolved)}: {road} names no user"
        scope = road.user if road.name == AS_USER else None
        return await issue_as(host, resolved, command, scope_user=scope, **kwargs)
    except Exception as error:  # noqa: BLE001 - caught_refusal re-raises any other class
        return caught_refusal(error, owed_error)


def asks_the_path(resolved: ResolvedCell) -> bool:
    """Whether the item asks ``login/path``: on a leg whose processes are real accounts', not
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


def judge_then_answers(after: CommandResult, label: str) -> None:
    """The call after the refusal answered before its budget ran out."""
    assert completed(after), f"{label}: a call naming no user after the refusal {described(after)}"


def judge_follow_up_user(after: CommandResult, resolved: ResolvedCell, label: str) -> None:
    """The call after the refusal answered as no one but the login.

    Completed: exactly the login. Timed out: otto keeps what printed before
    the budget ran out, so no line of it may be another user the cell
    reaches, or root. It sees only a line that is exactly such a name: a name
    inside a longer line, or one cut off by the deadline, passes unseen. Judged
    outside every part, so a wrong identity fails
    as itself, never as the declared ``then-answers`` break.
    """
    login = resolved.login or ""
    if completed(after):
        judge_owed(after, Answer(login), label, "the call after the refusal")
        return
    others = {ROOT_LOGIN, *(target.user for target in resolved.targets)} - {login}
    seen = sorted(others & {line.strip() for line in after.output.split("\n")})
    assert not seen, (
        f"{label}: the call after the refusal timed out having answered as {seen}: "
        f"{described(after)}"
    )


def user_roads(resolved: ResolvedCell, host: BaseHost, target: Target) -> "list[Road]":
    """The roads that name *target*: ``user=`` and ``as_user()``, and the named handle for
    the second user on the ``run`` item where a handle may open."""
    if not honours_user(host):
        return []
    roads = [Road(name, target.user) for name in NAMED_ROADS]
    if target.user == resolved.switch_user and switches_a_handle(resolved, host):
        roads.append(Road(HANDLE, target.user))
    return roads


def login_sudo_refused(resolved: ResolvedCell, host: BaseHost) -> "Denied | None":
    """What ``sudo=True`` by the login owes where sudo refuses it (``login/sudo/refused``);
    ``None`` where that part is not asked."""
    if (
        root_target(resolved) is not None
        or resolved.login in (None, ROOT_LOGIN)
        or not honours_sudo(host)
    ):
        return None
    owed = login_elevation_owed(resolved, ROOT_LOGIN)
    return owed if isinstance(owed, Denied) else None


def sudo_user_answer(resolved: ResolvedCell, target: Target) -> "tuple[str, str]":
    """The command ``sudo=True`` with *target*'s name sends, and the word it answers where
    sudo lets *target*.

    A stand-in proves identity only: root, by the who-am-I command. A real
    account proves root with itself as ``SUDO_USER`` (:data:`SUDO_PROBE`).
    """
    if not proves_files(resolved, target):
        return whoami_command(resolved), ROOT_LOGIN
    return SUDO_PROBE, f"{ROOT_LOGIN} {target.user}"


def sudo_user_owed(resolved: ResolvedCell, target: Target) -> "tuple[str, Answer | Denied]":
    """The command and what ``sudo=True`` with *target*'s name owes: :func:`sudo_user_answer`,
    by :func:`~tests.conformance._options.elevation_owed` for that account."""
    command, word = sudo_user_answer(resolved, target)
    return command, target_elevation_owed(resolved, target, word)


async def _recovery_fault(host: BaseHost, resolved: ResolvedCell) -> "BaseException | None":
    """:func:`leave_as_found`'s fault, or ``None``; never raises."""
    try:
        await leave_as_found(host, resolved)
    except Exception as fault:  # noqa: BLE001 - reported by the caller, beside the body's
        return fault
    return None


@contextlib.asynccontextmanager
async def _handle(host: BaseHost, user: "str | None"):
    """A named handle switched to *user*, or nothing where no handle road is asked."""
    if user is None:
        yield None
        return
    async with switched_handle(host, SESSION_NAME, user) as session:
        yield session


async def _denied_reads(
    host: BaseHost,
    resolved: ResolvedCell,
    setup: BaseHost,
    scratch: Path,
    owner: str,
    roads: "list[tuple[str, Road]]",
    session: Any,
) -> "tuple[OwnedFile, dict[str, Got], dict[str, Got]]":
    """A mode-600 file of *owner*'s read through each named road, then again at 644.

    *roads* pairs each part name with its road. The file is placed, opened up
    and removed through *setup*, outside every part.
    """
    refused: "dict[str, Got]" = {}
    allowed: "dict[str, Got]" = {}
    async with owned_file(setup, resolved, scratch, owner=owner) as file:
        read = read_command(resolved.vocabulary, file.path)
        for part, road in roads:
            refused[part] = await ask(host, resolved, road, read, session=session)
        await opened_up(setup, resolved, file)
        for part, road in roads:
            allowed[part] = await ask(host, resolved, road, read, session=session)
    return file, refused, allowed


ONLY_THE_LOGIN = (
    "no user to reach from the login: only a call naming no user is asked, and it answers the login"
)
"""The observable of a cell whose login reaches no one (a root login with no second user)."""


@pytest.mark.entries("run", "exec")
@pytest.mark.legs("proxied", "chained")
@pytest.mark.observable(
    "for each user the cell can reach and each way of naming them (user=, inside as_user(), "
    "and on run, except over a one-client console, a named handle after switch_user): the "
    "who-am-I command answers exactly that user, and, where file permissions are real, a "
    "mode-600 file of the login's is refused to them and read once it is 644; where the "
    "login may sudo, root reached with sudo=True and, where file permissions are real, a "
    "file only root may read read that way, else sudo's refusal naming the login and nothing "
    "of root; where the login may sudo and the cell declares a password for root, root "
    "reached by name the same way, and where the login may sudo and it declares none, otto's "
    "refusal of user='root' and a call naming no user then answering the login; where the "
    "second user's sudo is known, sudo=True with their name runs as root "
    "(with them as SUDO_USER where file permissions are real), or is refused naming them; "
    "on a leg and a root login, a call naming no user answers the login. On the "
    "runner, identity only"
)
async def test_a_command_runs_as_the_user_it_names(
    resolved_cell: ResolvedCell, remote_scratch: Path, note_observable: "Callable[[str], None]"
) -> None:
    """Each user each road reaches, and only them; a part each."""
    resolved = resolved_cell
    label = cell_label(resolved)
    parts = Parts(label)
    whoami = whoami_command(resolved)
    asked: "list[str]" = []

    def part(name: str):
        asked.append(name)
        return parts.part(name)

    after: "CommandResult | None" = None
    recovery: "BaseException | None" = None
    async with _opened_body_first(resolved, label) as host:
        targets = named_targets(resolved)
        handle_user = next(
            (r.user for t in targets for r in user_roads(resolved, host, t) if r.name == HANDLE),
            None,
        )
        async with _handle(host, handle_user) as session, setup_host(host, resolved) as setup:
            for target in targets:
                for road in user_roads(resolved, host, target):
                    got = await ask(host, resolved, road, whoami, session=session)
                    with part(f"{target.user}/{road.name}/is-user"):
                        judge_owed(got, Answer(target.user), label, f"{road.name} {target.user}")

            if asks_the_login(resolved):
                assert resolved.login is not None
                got = await ask(host, resolved, Road(NONE), whoami)
                with part("login/is-user"):
                    judge_owed(got, Answer(resolved.login), label, "a call naming no user")

            if asks_the_path(resolved):
                got = await ask(host, resolved, Road(NONE), ancestry_command(resolved))
                with part("login/path"):
                    judge_path(got, resolved, label)

            second = second_user_target(resolved)
            if second is not None and honours_user(host) and honours_sudo(host):
                owed, got = await ask_sudo_user(host, resolved, second, label)
                name = "refused" if isinstance(owed, Denied) else "is-root"
                with part(f"{second.user}/sudo/{name}"):
                    judge_owed(got, owed, label, f"sudo=True, user={second.user}")

            root = root_target(resolved)
            if root is not None:
                if honours_user(host) and resolved.root_by_name:
                    got = await ask(host, resolved, Road(USER, ROOT_LOGIN), whoami)
                    with part("root/user/is-user"):
                        judge_owed(got, Answer(ROOT_LOGIN), label, "user=root")
                if honours_sudo(host):
                    owed, got = await ask_login_sudo(host, resolved, label)
                    with part("root/sudo/is-user"):
                        judge_owed(got, owed, label, "sudo=True")
            elif (denied := login_sudo_refused(resolved, host)) is not None:
                got = await ask(
                    host, resolved, Road(SUDO, sudo=True), whoami, owed_error=owed_refusal(denied)
                )
                with part("login/sudo/refused"):
                    judge_owed(got, denied, label, "sudo=True by the login")

            if proves_files(resolved):
                await _ask_files(host, resolved, setup, remote_scratch, session, part, label)
        # LAST, outside every fixture: the refusal may leave the session at a prompt.
        if asks_root_refusal(resolved) and honours_user(host):
            after, recovery = await _ask_root_refused(host, resolved, part, label)
        # Judged before the host is closed, so a fault closing it never replaces this.
        if reaches_only_the_login(resolved):
            assert asked == ["login/is-user"], f"{label}: asked {asked}"
            note_observable(ONLY_THE_LOGIN)
        _finish(resolved, parts, after, recovery, label)


def _beside(
    body: "BaseException | None",
    fault: BaseException,
    resolved: ResolvedCell,
    label: str,
    what: str,
) -> BaseException:
    """What the item raises when *what* (a cleanup step) faulted with *fault*.

    The fault alone where the body passed. Beside a body failure, the fault
    is logged and the body's failure is raised; where that failure is the
    declared one, it is raised joined with the fault as a plain
    AssertionError, so the expected failure never absorbs a cleanup fault.
    """
    if body is None:
        return fault
    _LOG.error("%s: %s failed beside a failure: %r", label, what, fault)
    known = expected_item_failure(resolved, _ITEM)
    if known is not None and isinstance(body, known.raises):
        joined = AssertionError(f"{body}\nand {what} failed: {fault!r}")
        joined.__cause__ = fault
        return joined
    return body


@contextlib.asynccontextmanager
async def _opened_body_first(resolved: ResolvedCell, label: str) -> AsyncIterator[BaseHost]:
    """The cell's host (:func:`~tests.conformance._entry.opened`), where a fault closing it
    never replaces the body's failure (:func:`_beside`)."""
    body: "BaseException | None" = None
    try:
        async with opened(resolved) as host:
            try:
                yield host
            except BaseException as failed:
                body = failed
                raise
    except Exception as exiting:
        if body is None or exiting is body:
            raise
        if not isinstance(body, Exception):
            # A cancellation or an interrupt stays itself; the close fault is logged.
            _LOG.error("%s: closing the host failed beside %r: %r", label, body, exiting)
            raise body from exiting
        raised = _beside(body, exiting, resolved, label, "closing the host")
        # The chain _beside set (a joined failure's cause) is kept as it is.
        raise raised from raised.__cause__


def _finish(
    resolved: ResolvedCell,
    parts: Parts,
    after: "CommandResult | None",
    recovery: "BaseException | None",
    label: str,
) -> None:
    """Raise the item's failure, if any: the body's, then a recovery fault beside it.

    The body's failure is the parts that failed and a follow-up that answered
    as someone other than the login (:func:`judge_follow_up_user`); the two
    together raise as neither alone, so the declared failure never absorbs a
    wrong identity. A fault leaving the device as found raises by itself only
    when the body passed; beside a body failure it is logged, and where that
    failure is the declared one it is raised with it, so the expected failure
    never absorbs it either.
    """
    body: "AssertionError | None" = None
    try:
        parts.finish()
    except PartsFailed as failed:
        body = failed
    if after is not None:
        try:
            judge_follow_up_user(after, resolved, label)
        except AssertionError as wrong:
            body = wrong if body is None else AssertionError(f"{wrong}\n{body}")
    if recovery is not None:
        raise _beside(body, recovery, resolved, label, "leaving the device as found")
    if body is not None:
        raise body


async def _ask_root_refused(
    host: BaseHost, resolved: ResolvedCell, part: "Callable[[str], Any]", label: str
) -> "tuple[CommandResult, BaseException | None]":
    """``user="root"`` refused and the next call, then the device left as found where the
    refusal leaves the session at a prompt.

    Answers the follow-up call's value, for :func:`_finish` to judge once the
    parts are judged, and the fault leaving the device as found, if any. The
    device is left as found in ``finally``, so on any way out, a cancellation
    included; where the body raised, the fault is logged beside it and the
    body's error propagates.
    """
    whoami = whoami_command(resolved)
    leaves = refusal_leaves_the_session_at_the_prompt(resolved)
    passed = False
    fault: "BaseException | None" = None
    try:
        refused = await ask(
            host, resolved, Road(USER, ROOT_LOGIN), whoami, owed_error=ROOT_BY_NAME_REFUSED
        )
        with part(REFUSED):
            judge_refusal(refused, ROOT_BY_NAME_REFUSED, label, "user=root")
        after = await ask(host, resolved, Road(NONE), whoami, timeout=FOLLOW_UP_S)
        assert isinstance(after, CommandResult)
        with part(THEN_ANSWERS):
            judge_then_answers(after, label)
        passed = True
    finally:
        if leaves:
            fault = await _recovery_fault(host, resolved)
            if fault is not None and not passed:
                _LOG.error(
                    "%s: leaving the device as found failed beside a failure: %r", label, fault
                )
    return after, fault


HOP_PART_NAMES = ("login/denied", "login/denied-middle")
"""The part a leg's login is asked of each account its session passed through, in order: the
one it connected as, then the one between (on the chained leg)."""


def hop_parts(resolved: ResolvedCell) -> "list[tuple[str, str]]":
    """Each part a leg's login is asked of an account its session passed through, with that
    account (:data:`HOP_PART_NAMES`, one per hop)."""
    assert len(resolved.hops) <= len(HOP_PART_NAMES), (
        f"{cell_label(resolved)}: {len(resolved.hops)} hops; name the parts of the further ones"
    )
    return list(zip(HOP_PART_NAMES, resolved.hops, strict=False))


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


async def _ask_files(
    host: BaseHost,
    resolved: ResolvedCell,
    setup: BaseHost,
    scratch: Path,
    session: Any,
    part: "Callable[[str], Any]",
    label: str,
) -> None:
    """The ``denied`` and ``reaches`` parts, on a cell whose file permissions are real."""
    login = resolved.login
    assert login is not None
    named = [
        (f"{target.user}/{road.name}/denied", road)
        for target in named_targets(resolved)
        if proves_files(resolved, target)
        for road in user_roads(resolved, host, target)
    ]
    owners = {part_name: login for part_name, _ in named}
    if is_leg(resolved):
        # The leg's login is refused a file of each account its session passed
        # through: the first is the declared setup login, whose road the
        # fixture proved; each further one is a hop of its own.
        assert resolved.hops[:1] == (resolved.setup_login,), (
            f"{label}: the leg's first hop {resolved.hops[:1]} is not its setup login"
        )
        for part_name, hop in hop_parts(resolved):
            assert hop != login, f"{label}: a hop is the leg's own {login!r}"
            named.append((part_name, Road(NONE)))
            owners[part_name] = hop
    for owner in dict.fromkeys(owners.values()):
        roads = [(name, road) for name, road in named if owners[name] == owner]
        file, refused, allowed = await _denied_reads(
            host, resolved, setup, scratch, owner, roads, session
        )
        _judge_denied_into(part, label, file, refused, allowed)

    vias = [
        (target, road)
        for target in named_targets(resolved)
        if target.reached_by == PROXY and target.via not in (None, login, target.user)
        for road in user_roads(resolved, host, target)
    ]
    for via in dict.fromkeys(target.via for target, _ in vias):
        assert via is not None
        roads = [(f"{t.user}/{r.name}/denied-via", r) for t, r in vias if t.via == via]
        file, refused, allowed = await _denied_reads(
            host, resolved, setup, scratch, via, roads, session
        )
        _judge_denied_into(part, label, file, refused, allowed)

    if root_target(resolved) is not None:
        await _ask_root_file(host, resolved, setup, scratch, part, label)


def _judge_denied_into(
    part: "Callable[[str], Any]",
    label: str,
    file: OwnedFile,
    refused: "dict[str, Got]",
    allowed: "dict[str, Got]",
) -> None:
    for name, got in refused.items():
        with part(name):
            judge_refused(got, file, label, f"{name}, at mode 600")
            judge_read(allowed[name], file, label, f"{name}, at mode 644")


async def _ask_root_file(
    host: BaseHost,
    resolved: ResolvedCell,
    setup: BaseHost,
    scratch: Path,
    part: "Callable[[str], Any]",
    label: str,
) -> None:
    """Root reads a file only root may, with ``sudo=True`` and, where the cell can, by name;
    the login is refused it."""
    by_name: "Got | None" = None
    async with owned_file(setup, resolved, scratch, owner=ROOT_LOGIN) as file:
        read = read_command(resolved.vocabulary, file.path)
        # Outside every part: a login that reads root's file makes both parts vacuous.
        judge_refused(await ask(host, resolved, Road(NONE), read), file, label, "the login")
        if resolved.root_by_name:
            by_name = await ask(host, resolved, Road(USER, ROOT_LOGIN), read)
        elevated_owed = login_elevation_owed(resolved, file.token)
        await forget_sudo_timestamp(host, resolved, label, elevated_owed, resolved.login_sudo)
        elevated = await ask(host, resolved, Road(SUDO, sudo=True), read)
    if by_name is not None:
        with part("root/user/reaches"):
            judge_read(by_name, file, label, "user=root")
    with part("root/sudo/reaches"):
        judge_owed(elevated, elevated_owed, label, "sudo=True")


# ==========================================================================
# POSITIVE CONTROL -- proof that this observable CAN GO RED on this cell
# ==========================================================================


@pytest.mark.entries("run", "exec")
@pytest.mark.legs("proxied", "chained")
@pytest.mark.positive_control("identity-command")
async def test_control_a_wrong_user_or_a_readable_file_is_refused(
    resolved_cell: ResolvedCell, remote_scratch: Path
) -> None:
    """Each judge the item uses on this cell passes the cell's own answer and refuses a wrong one.

    Down ``user=`` the cell's first user reached by name. The who-am-I judge
    passes their answer and refuses the login's own. Where file permissions
    are real: the denial judge passes their refusal of a mode-600 file of the
    login's, and refuses that refusal timed out, the same value with the token
    in it, the same refusal naming another path, their read of a path that
    never existed, and their read once the file is 644, which the read judge
    passes and which it refuses offered as the refusal; where root is a
    target, root's read (by name where the cell can name root, else with
    ``sudo=True``) passes and the login's refused read offered as root's is
    refused. Where the cell cannot name root: otto's refusal of
    ``user="root"`` (asked of the host where that leaves no session at a
    prompt, else in otto's own words) passes, and the refusal judge refuses a
    success, another ``LoginProxyError`` and the refusal naming another
    account; the who-am-I judge refuses the refusal offered as root's answer;
    the follow-up judges pass the login's answer and refuse a follow-up that
    timed out, one answering as root, and one that printed root and then timed
    out. ``sudo=True`` with the second user, and by a login that may not sudo:
    the judge passes the cell's answer; for a root answer it refuses another
    ``SUDO_USER`` (or another user) and that answer offered as a refusal; for
    a refusal it refuses a success and the refusal naming another account.
    No product is patched.
    """
    resolved = resolved_cell
    label = cell_label(resolved)
    whoami = whoami_command(resolved)
    target = next(iter(named_targets(resolved)), None)
    wrong: "dict[str, Callable[[], None]]" = {}
    async with opened(resolved) as host, setup_host(host, resolved) as setup:
        assert honours_user(host), f"{label}: the host refuses user="
        if target is not None:
            road = Road(USER, target.user)
            own = await ask(host, resolved, road, whoami)
            plain = await ask(host, resolved, Road(NONE), whoami)
            judge_owed(own, Answer(target.user), label, "the honest who-am-I")
            wrong["the login's own who-am-I"] = lambda: judge_owed(
                plain, Answer(target.user), label, "control"
            )
            if proves_files(resolved, target):
                wrong |= await _control_files(host, resolved, setup, remote_scratch, road, label)
        elif asks_the_login(resolved):
            # The item's `login/is-user`: the plain answer is the login's.
            assert resolved.login is not None
            login = resolved.login
            plain = await ask(host, resolved, Road(NONE), whoami)
            judge_owed(plain, Answer(login), label, "the login's who-am-I")
            other = (
                dataclasses.replace(plain, output=f"{plain.output}-not")
                if isinstance(plain, CommandResult)
                else plain
            )
            wrong["another user's who-am-I"] = lambda: judge_owed(
                other, Answer(login), label, "control"
            )
        else:
            # Root by elevation is the only user to reach: the item's `root/sudo/is-user`.
            assert root_target(resolved) is not None, f"{label}: no user for the control"
            assert honours_sudo(host), f"{label}: the host refuses sudo="
            owed, elevated = await ask_login_sudo(host, resolved, label)
            judge_owed(elevated, owed, label, "the honest sudo=True")
            plain = await ask(host, resolved, Road(NONE), whoami)
            wrong["the login's who-am-I offered as root's"] = lambda: judge_owed(
                plain, owed, label, "control"
            )
        if asks_the_path(resolved):
            wrong |= await _control_path(host, resolved, label)
        second = second_user_target(resolved)
        if second is not None and honours_sudo(host):
            wrong |= await _control_sudo_user(host, resolved, second, label)
        if (denied := login_sudo_refused(resolved, host)) is not None:
            got = await ask(
                host, resolved, Road(SUDO, sudo=True), whoami, owed_error=owed_refusal(denied)
            )
            judge_owed(got, denied, label, "the honest sudo=True by the login")
            wrong |= _control_denied(got, denied, ROOT_LOGIN, label, "sudo=True by the login")
        if asks_root_refusal(resolved):
            wrong |= await _control_root_refusal(host, resolved, label)
    passed = await passing_directions(wrong)
    assert not passed, f"{label}: the judges passed {passed}"


async def _control_path(
    host: BaseHost, resolved: ResolvedCell, label: str
) -> "dict[str, Callable[[], None]]":
    """The path judge passes the leg's walk, and refuses the same walk with each hop's
    processes taken out (a product that skipped that hop; on the chained leg the middle
    account's too), the connection's own process kept so the walk stays complete; and the
    walk with the login's processes shown as another account's."""
    got = await ask(host, resolved, Road(NONE), ancestry_command(resolved))
    judge_path(got, resolved, label)
    assert isinstance(got, CommandResult)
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


async def _control_files(
    host: BaseHost, resolved: ResolvedCell, setup: BaseHost, scratch: Path, road: Road, label: str
) -> "dict[str, Callable[[], None]]":
    """The denial and read judges, honest and wrong, on a mode-600 file of the login's."""
    assert resolved.login is not None
    wrong: "dict[str, Callable[[], None]]" = {}
    words = resolved.vocabulary
    async with owned_file(setup, resolved, scratch, owner=resolved.login) as file:
        read = read_command(words, file.path)
        denied = await ask(host, resolved, road, read)
        absent = scratch / f"{fresh_token()}.absent"
        never = await ask(host, resolved, road, read_command(words, absent))
        await opened_up(setup, resolved, file)
        allowed = await ask(host, resolved, road, read)
    judge_refused(denied, file, label, "the honest refusal")
    judge_read(allowed, file, label, "the honest read at 644")
    assert isinstance(denied, CommandResult)
    timed_out = dataclasses.replace(denied, timed_out=True)
    shown = dataclasses.replace(denied, output=f"{denied.output}\n{file.token}")
    elsewhere = dataclasses.replace(
        denied, output=denied.output.replace(str(file.path), str(absent))
    )
    wrong |= {
        "a refusal that timed out": lambda: judge_refused(timed_out, file, label, "c"),
        "a refusal showing the token": lambda: judge_refused(shown, file, label, "c"),
        "a refusal of another path": lambda: judge_refused(elsewhere, file, label, "c"),
        "a path that never existed": lambda: judge_refused(never, file, label, "c"),
        "a file the user could already read": lambda: judge_refused(allowed, file, label, "c"),
        "a refusal offered as a read": lambda: judge_read(denied, file, label, "c"),
    }
    if root_target(resolved) is not None:
        root_road = Road(USER, ROOT_LOGIN) if resolved.root_by_name else Road(SUDO, sudo=True)
        async with owned_file(setup, resolved, scratch, owner=ROOT_LOGIN) as root_file:
            owed = (
                Answer(root_file.token)
                if resolved.root_by_name
                else login_elevation_owed(resolved, root_file.token)
            )
            root_read = read_command(words, root_file.path)
            refused = await ask(host, resolved, Road(NONE), root_read)
            await forget_sudo_timestamp(host, resolved, label, owed, resolved.login_sudo)
            reached = await ask(host, resolved, root_road, root_read)
        judge_owed(reached, owed, label, "root's honest read")
        wrong["the login's refused read as root's"] = lambda: judge_owed(refused, owed, label, "c")
    return wrong


async def _control_root_refusal(
    host: BaseHost, resolved: ResolvedCell, label: str
) -> "dict[str, Callable[[], None]]":
    """otto's refusal of ``user="root"``, its wrong look-alikes, and the follow-up judges.

    The refusal is asked of the host where that leaves no session at
    ``su``'s prompt (:func:`refusal_leaves_the_session_at_the_prompt`); where
    it would, it is a ``LoginProxyError`` saying the one product sentence the
    matcher reads (:meth:`~tests.conformance._options.Refusal.spoken`, the
    cell's label in place of the host's id, otto's advice after it left out),
    so the control never leaves a session, or a console, at a prompt. Its
    wrong look-alikes: a success, another ``LoginProxyError`` sentence, the
    sentence about another account, and the right account named outside the
    sentence. The follow-up judges are offered values.
    """
    whoami = whoami_command(resolved)
    if refusal_leaves_the_session_at_the_prompt(resolved):
        refusal: Got = LoginProxyError(ROOT_BY_NAME_REFUSED.spoken(label))
    else:
        refusal = await ask(
            host, resolved, Road(USER, ROOT_LOGIN), whoami, owed_error=ROOT_BY_NAME_REFUSED
        )
    judge_refusal(refusal, ROOT_BY_NAME_REFUSED, label, "the honest refusal")
    assert isinstance(refusal, LoginProxyError)
    success = CommandResult(status=Status.Success, output=ROOT_LOGIN, command=whoami, retcode=0)
    again = LoginProxyError(
        f"{label}: {ROOT_LOGIN!r} asked for a password again after one was sent"
    )
    another = LoginProxyError(naming_another(str(refusal), ROOT_LOGIN))
    misplaced = LoginProxyError(
        f"{ROOT_LOGIN}" + naming_another(ROOT_BY_NAME_REFUSED.spoken(""), ROOT_LOGIN)
    )
    login = resolved.login or ""
    answers = CommandResult(status=Status.Success, output=login, command=whoami, retcode=0)
    timed_out = CommandResult(
        status=Status.Error,
        output=f"Command timed out after {FOLLOW_UP_S}s",
        command=whoami,
        retcode=-1,
        timed_out=True,
    )
    as_root = dataclasses.replace(answers, output=ROOT_LOGIN)
    root_then_lost = dataclasses.replace(timed_out, output=f"{timed_out.output}\n{ROOT_LOGIN}")
    judge_owed(success, Answer(ROOT_LOGIN), label, "root's answer")
    judge_then_answers(answers, label)
    judge_follow_up_user(answers, resolved, label)
    judge_follow_up_user(timed_out, resolved, label)
    return {
        "a success offered as the refusal": lambda: judge_refusal(
            success, ROOT_BY_NAME_REFUSED, label, "c"
        ),
        "another LoginProxyError offered as the refusal": lambda: judge_refusal(
            again, ROOT_BY_NAME_REFUSED, label, "c"
        ),
        "the refusal naming another account": lambda: judge_refusal(
            another, ROOT_BY_NAME_REFUSED, label, "c"
        ),
        "the account named outside the refusal's sentence": lambda: judge_refusal(
            misplaced, ROOT_BY_NAME_REFUSED, label, "c"
        ),
        "the refusal offered as a success": lambda: judge_owed(
            refusal, Answer(ROOT_LOGIN), label, "c"
        ),
        "a follow-up that timed out": lambda: judge_then_answers(timed_out, label),
        "a follow-up answering as root": lambda: judge_follow_up_user(as_root, resolved, label),
        "a follow-up that printed root, then timed out": lambda: judge_follow_up_user(
            root_then_lost, resolved, label
        ),
    }


def _control_denied(
    got: Got, owed: Denied, success_word: str, label: str, what: str
) -> "dict[str, Callable[[], None]]":
    """The cell's own sudo refusal judge, offered a success and the refusal naming another
    account, in the shape the entry gives it (a value on ``run``, an error on ``exec``)."""
    command = got.command if isinstance(got, CommandResult) else SUDO_PROBE
    success = CommandResult(status=Status.Success, output=success_word, command=command, retcode=0)
    if isinstance(got, BaseException):
        other: Got = type(got)(naming_another(str(got), owed.login))
        misplaced: Got = type(got)(f"{owed.login}: {other}")
    else:
        other = dataclasses.replace(got, output=naming_another(got.output, owed.login))
        misplaced = dataclasses.replace(other, output=f"{other.output}\n{owed.login}")
    return {
        f"the account named outside sudo's refusal ({what})": lambda: judge_owed(
            misplaced, owed, label, what
        ),
        f"sudo's refusal offered as a success ({what})": lambda: judge_owed(
            got, Answer(success_word), label, what
        ),
        f"a success offered as sudo's refusal ({what})": lambda: judge_owed(
            success, owed, label, what
        ),
        f"sudo's refusal naming another account ({what})": lambda: judge_owed(
            other, owed, label, what
        ),
    }


async def ask_login_sudo(
    host: BaseHost, resolved: ResolvedCell, label: str
) -> "tuple[Answer | Denied, Got]":
    """The who-am-I command with ``sudo=True`` and no user named, as the item and its
    control both send it: what the login's elevation owes, sudo asked again where
    judged, and the answer."""
    owed = login_elevation_owed(resolved, ROOT_LOGIN)
    await forget_sudo_timestamp(host, resolved, label, owed, resolved.login_sudo)
    road = Road(SUDO, sudo=True)
    got = await ask(host, resolved, road, whoami_command(resolved), owed_error=owed_refusal(owed))
    return owed, got


async def ask_sudo_user(
    host: BaseHost, resolved: ResolvedCell, second: Target, label: str
) -> "tuple[Answer | Denied, Got]":
    """``sudo=True`` with *second*'s name, as the item and its control both send it: what
    it owes (:func:`sudo_user_owed`), sudo asked again where judged, and the answer."""
    command, owed = sudo_user_owed(resolved, second)
    road = Road(SUDO, second.user, sudo=True)
    await forget_sudo_timestamp(host, resolved, label, owed, second.sudo, account=second.user)
    return owed, await ask(host, resolved, road, command, owed_error=owed_refusal(owed))


async def _control_sudo_user(
    host: BaseHost, resolved: ResolvedCell, second: Target, label: str
) -> "dict[str, Callable[[], None]]":
    """``sudo=True`` with the second user's name: the honest answer, and the wrong ones."""
    owed, got = await ask_sudo_user(host, resolved, second, label)
    judge_owed(got, owed, label, "the honest sudo=True with a user")
    what = f"sudo=True, user={second.user}"
    if isinstance(owed, Denied):
        _, word = sudo_user_answer(resolved, second)
        return _control_denied(got, owed, word, label, what)
    assert isinstance(got, CommandResult)
    other = dataclasses.replace(got, output=got.output.replace(second.user, REFUSED_USER))
    if other.output == got.output:
        other = dataclasses.replace(got, output=f"{got.output} {REFUSED_USER}")
    return {
        "another SUDO_USER or user": lambda: judge_owed(other, owed, label, what),
        "a success offered as a refusal": lambda: judge_owed(got, Denied(second.user), label, what),
    }
