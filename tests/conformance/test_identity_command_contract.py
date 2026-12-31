"""A command sent as a user runs as that user, and only as them.

For each user a cell can reach (:attr:`~tests.conformance._resolved.ResolvedCell.targets`)
and each road that reaches them -- ``user=``, an ``as_user()`` scope, and, on
the ``session`` item alone, a named handle after ``switch_user`` -- the item asks two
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
user must then answer the login (``root/user/then-answers``): a row of its own
(``test_identity_root_refused_contract.py``), asked with the functions here. On the bed
that refusal leaves the session it ran on at ``su``'s prompt: the ``run``
session, and on a console, whose ``exec`` shares the one line, the ``exec``
one too (:func:`refusal_leaves_the_session_at_the_prompt`). So a refused call
and its follow-up are an item's LAST calls, after every file is removed,
and where the follow-up does not answer the login the device is then left as
found (:func:`~tests.conformance._identity.after_refusal`). A follow-up that
answers as anyone but the login, or that timed out having printed anything but
a password prompt, fails as itself, never as that part
(:func:`judge_follow_up_user`); one that never ran answered as no one. Where the
device cannot be left as found, nothing more is asked of it, and the item fails as
itself, with that fault and what failed before it. A second user is also asked with
``sudo=True`` and their name: ``<user>/sudo/is-root`` (root, with the second user as
``SUDO_USER``) where sudo lets them, ``<user>/sudo/refused`` where it does
not. A login that may not sudo is asked ``login/sudo/refused``. A refusal
counts only where it names the account refused
(:class:`~tests.conformance._options.Refusal`).

A login the lab declares and the server refuses
(:func:`~tests.conformance._options.server_refused_targets`) is asked down ``user=`` and
``as_user()``, on every cell and leg alike: ``<user>/<road>/refused`` owes an error that
denies the call and names them (:class:`~tests.conformance._options.ServerRefusal`), whatever
the login may elevate to: nothing falls back to ``sudo`` or ``su``. Then
``<user>/<road>/then-answers`` owes an answer to the next call, so no session was left at a
prompt. Both are made and judged as root's refusal and its follow-up are, by one sequence
(:func:`ask_refused`). Any error of such a call is its part's
answer and never the item's. They are asked once the other users' files are gone.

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
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from otto.host.host import BaseHost
from otto.host.identity import ROOT_LOGIN
from otto.host.login_proxy import LoginProxyError
from otto.result import CommandResult, Status
from tests.conformance._entry import RUN, SESSION, closed_beside, is_leg, on_console, opened
from tests.conformance._identity import (
    ANSWERS_CASE,
    FOLLOW_UP_TIMED_OUT,
    REFUSED_CASE,
    ROOT_BY_NAME_REFUSED,
    AfterRefusal,
    after_refusal,
    ancestry_command,
    asks_the_login,
    asks_the_path,
    dials_a_named_user,
    has_a_user_to_ask,
    judge_owed,
    judge_path,
    judge_refusal,
    never_ran,
    never_ran_result,
    passing_directions,
    prove_accounts,
    reaches_only_the_login,
    root_target,
    run_on_handle,
    server_refusal,
    switched_handle,
    takes_a_handle,
    timed_out_follow_up,
    whoami_command,
    wrong_server_refusals,
    wrong_walks,
)
from tests.conformance._known_failure import REFUSED_LOGIN_ISSUE, ROOT_REFUSAL_ISSUE, KnownFailure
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
    server_refused_targets,
    switch_tried,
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
from tests.conformance._parts import Parts, parts_failed
from tests.conformance._resolved import (
    PROXY,
    ResolvedCell,
    Target,
)
from tests.conformance._sample import cell_label

pytestmark = [pytest.mark.asyncio, pytest.mark.conformance]

USER, AS_USER, HANDLE, NONE, SUDO = USER_ROAD, AS_USER_ROAD, "handle", "none", "sudo"
"""The roads: ``user=``, an ``as_user()`` scope, a named handle after ``switch_user``, a
call naming no user, and ``sudo=True``."""

SESSION_NAME = "otto-cf-identity"
"""The name the item opens the named handle it switches under."""

SUDO_PROBE = "sh -c 'echo \"$(id -un) ${SUDO_USER-}\"'"
"""Prints the effective user and ``SUDO_USER`` on one line, as one word to an elevated call."""

_ITEM = "test_a_command_runs_as_the_user_it_names"

ROOT_REFUSED, ROOT_ANSWERS = f"root/user/{REFUSED_CASE}", f"root/user/{ANSWERS_CASE}"
"""The parts asked where the cell cannot answer ``user="root"``."""


def left_at_the_prompt(who: str, parts: "list[str]") -> KnownFailure:
    """The defect that fails *parts*, each the call after otto refused *who*."""
    return KnownFailure(
        reason=f"after otto refuses {who}, the session it ran on is left at su's password prompt "
        f"and the next call times out or is reported as never run (#{ROOT_REFUSAL_ISSUE})",
        raises=parts_failed(*parts),
    )


def asked_parts(resolved: ResolvedCell, test_name: str) -> "list[str]":
    """Every part *test_name* asks on *resolved*, whose host honours ``user=`` and ``sudo=``."""
    by_session = resolved.entry == SESSION
    names = [f"{target.user}/{road}/is-user" for target, road in named_calls(resolved)]
    if not by_session:
        names += ["login/is-user"] if asks_the_login(resolved) else []
        names += ["login/path"] if asks_the_path(resolved) else []
        second = second_user_target(resolved)
        if second is not None:
            _, owed = sudo_user_owed(resolved, second)
            names.append(
                f"{second.user}/sudo/{'refused' if isinstance(owed, Denied) else 'is-root'}"
            )
        if root_target(resolved) is not None:
            names += ["root/user/is-user"] if resolved.root_by_name else []
            names.append("root/sudo/is-user")
        elif login_sudo_denied(resolved) is not None:
            names.append("login/sudo/refused")
    if proves_files(resolved):
        names += _file_parts(resolved)
    return names + [
        f"{call.prefix}/{case}"
        for call in refused_calls(resolved)
        for case in (REFUSED_CASE, ANSWERS_CASE)
    ]


def _file_parts(resolved: ResolvedCell) -> "list[str]":
    """The parts of :func:`_ask_files` on *resolved*."""
    names = [
        f"{target.user}/{road}/denied"
        for target, road in named_calls(resolved)
        if proves_files(resolved, target)
    ]
    if resolved.entry != SESSION and is_leg(resolved):
        names += [name for name, _ in hop_parts(resolved)]
    names += [
        f"{target.user}/{road}/denied-via"
        for target, road in named_calls(resolved)
        if passes_through_another(resolved, target)
    ]
    if resolved.entry != SESSION and root_target(resolved) is not None:
        names += ["root/user/reaches"] if resolved.root_by_name else []
        names.append("root/sudo/reaches")
    return names


def expected_item_failure(resolved: ResolvedCell, test_name: str) -> "KnownFailure | None":
    """Two defects, as one failure of the parts each fails: on the roads where otto types
    ``su`` for a declared login the server refuses, that call is not the refusal owed
    (:attr:`RefusedCall.defect`, of the calls the item makes: :func:`refused_calls`); and where
    such a refused ``su`` leaves the session at its prompt, the next call does not answer: it times
    out, or is reported as never run."""
    if test_name != _ITEM:
        return None
    tried = [call.prefix for call in refused_calls(resolved) if call.defect is not None]
    if not tried:
        return None
    refused = "a declared login the server refuses"
    said = [f"otto types su for {refused}, instead of denying the call (#{REFUSED_LOGIN_ISSUE})"]
    failing = [f"{prefix}/{REFUSED_CASE}" for prefix in tried]
    if refusal_leaves_the_session_at_the_prompt(resolved):
        answers = [f"{prefix}/{ANSWERS_CASE}" for prefix in tried]
        said.append(left_at_the_prompt(refused, answers).reason)
        failing += answers
    return KnownFailure(reason="; ".join(said), raises=parts_failed(*failing))


def types_a_switch(resolved: ResolvedCell, road: str) -> bool:
    """Whether otto types ``su`` today down *road* for a declared login the server refuses: down
    every one but ``exec`` with ``user=`` where that opens a connection as them
    (:func:`~tests.conformance._identity.dials_a_named_user`)."""
    return resolved.entry == RUN or road != USER or not dials_a_named_user(resolved)


def refusal_leaves_the_session_at_the_prompt(resolved: ResolvedCell) -> bool:
    """Whether a refused ``su``, ``user="root"``'s or that of a declared login the server
    refuses, leaves this entry's session at its prompt.

    THE ONE PREDICATE for the declared failure, and for the control, which never leaves a
    session there. ``run``:
    measured on ssh, telnet and console. ``exec``: on a console only, whose
    ``exec`` shares the one line with ``run``; ssh and telnet ``exec`` were
    measured answering the next call.
    """
    return resolved.entry == RUN or on_console(resolved)


def applicable_cell(resolved: ResolvedCell) -> bool:
    """A cell with a user to reach, or a root login, that can name the user and hold a file;
    and, on the ``session`` entry, whose second user a named handle can be switched to.

    Read off the cell's own facts by
    :func:`~tests.conformance._identity.has_a_user_to_ask`: its ``targets``,
    whether its login is ``ROOT_LOGIN``, its vocabulary's ``whoami_command``
    and its ``remote_scratch``.
    """
    if resolved.entry == SESSION and not takes_a_handle(resolved):
        return False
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


def judge_then_answers(after: CommandResult, label: str) -> None:
    """The call after the refusal answered: it ran, and before its budget ran out."""
    said = f"{label}: a call naming no user after the refusal {described(after)}"
    assert completed(after), said
    assert not never_ran(after), said


_LEFT_AT_A_PROMPT = re.compile(
    re.escape(FOLLOW_UP_TIMED_OUT) + r"(?:\n[ \t]*[Pp]assword:[ \t]*)*\n?"
)
"""The whole value of a call that timed out in a session left at ``su``'s password prompt:
otto's line, and the prompt where it was printed again."""


def judge_follow_up_user(after: CommandResult, resolved: ResolvedCell, label: str) -> None:
    """The call after the refusal answered as no one but the login.

    Completed: exactly the login. Timed out: otto keeps what printed before
    the budget ran out, and that is nothing, as measured on the bed, or a
    password prompt (:data:`_LEFT_AT_A_PROMPT`). Never ran
    (:func:`~tests.conformance._identity.never_ran`): otto's own sentence
    stands in place of any answer, so it names no one. Anything else is
    another account's answer, whether the lab declares it or not, or no one
    knows what. Judged outside every part, so it fails as itself, never as
    the declared ``then-answers`` break.
    """
    login = resolved.login or ""
    if never_ran(after):
        return
    if completed(after):
        judge_owed(after, Answer(login), label, "the call after the refusal")
        return
    printed = after.output.removeprefix(FOLLOW_UP_TIMED_OUT).strip("\n")
    assert _LEFT_AT_A_PROMPT.fullmatch(after.output), (
        f"{label}: the call after the refusal timed out having printed {printed!r}: "
        f"{described(after)}"
    )


def named_roads(resolved: ResolvedCell) -> "tuple[str, ...]":
    """The roads by which *resolved*'s entry names a user: its own handle on ``session``, else
    ``user=`` and ``as_user()``."""
    return (HANDLE,) if resolved.entry == SESSION else NAMED_ROADS


def named_calls(resolved: ResolvedCell) -> "list[tuple[Target, str]]":
    """Each user *resolved*'s item names and each road it names them by (:func:`named_roads`), in
    order; a handle is switched to the second user alone."""
    return [
        (target, road)
        for target in named_targets(resolved)
        if resolved.entry != SESSION or target.user == resolved.switch_user
        for road in named_roads(resolved)
    ]


def user_roads(resolved: ResolvedCell, host: BaseHost, target: Target) -> "list[Road]":
    """The roads that name *target* (:func:`named_calls`), where *host* honours a user."""
    if not honours_user(host):
        return []
    return [Road(road, one.user) for one, road in named_calls(resolved) if one == target]


def passes_through_another(resolved: ResolvedCell, target: Target) -> bool:
    """Whether *target* is reached through a proxy from an account that is neither the login nor
    themselves, whose files they are asked not to read (``<user>/<road>/denied-via``)."""
    return target.reached_by == PROXY and target.via not in (None, resolved.login, target.user)


def login_sudo_refused(resolved: ResolvedCell, host: BaseHost) -> "Denied | None":
    """What ``sudo=True`` by the login owes where sudo refuses it (``login/sudo/refused``);
    ``None`` where that part is not asked (:func:`login_sudo_denied`)."""
    return login_sudo_denied(resolved) if honours_sudo(host) else None


def login_sudo_denied(resolved: ResolvedCell) -> "Denied | None":
    """:func:`login_sudo_refused` of a host that honours ``sudo=``."""
    if root_target(resolved) is not None or resolved.login in (None, ROOT_LOGIN):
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


@contextlib.asynccontextmanager
async def _handle(host: BaseHost, resolved: ResolvedCell):
    """The ``session`` item's named handle, switched to the second user; nothing on another
    entry."""
    if resolved.entry != SESSION:
        yield None
        return
    assert honours_user(host), f"{cell_label(resolved)}: the host refuses a user"
    assert resolved.switch_user is not None
    async with switched_handle(host, SESSION_NAME, resolved.switch_user) as session:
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


@pytest.mark.entries("run", "exec", "session")
@pytest.mark.legs("proxied", "chained")
@pytest.mark.observable(
    "for each user the cell can reach and each way of naming them (user= and inside as_user(), "
    "and on the session item a named handle after switch_user): the "
    "who-am-I command answers exactly that user, and, where file permissions are real, a "
    "mode-600 file of the login's is refused to them and read once it is 644; where the "
    "login may sudo, root reached with sudo=True and, where file permissions are real, a "
    "file only root may read read that way, else sudo's refusal naming the login and nothing "
    "of root; where the login may sudo and the cell declares a password for root, root "
    "reached by name the same way; where the "
    "second user's sudo is known, sudo=True with their name runs as root "
    "(with them as SUDO_USER where file permissions are real), or is refused naming them; "
    "a user declared as a login the server refuses is denied by name with user= and inside "
    "as_user(), whatever the login may do, and the next call answers the login; "
    "on a leg and a root login, a call naming no user answers the login. On the "
    "runner, identity only"
)
async def test_a_command_runs_as_the_user_it_names(
    resolved_cell: ResolvedCell, remote_scratch: Path, note_observable: "Callable[[str], None]"
) -> None:
    """Each user each road reaches, and only them; a part each."""
    resolved = resolved_cell
    label = cell_label(resolved)
    parts = Parts(label, asked_parts(resolved, _ITEM))
    whoami = whoami_command(resolved)
    asked: "list[str]" = []

    def part(name: str, known: bool = True):
        asked.append(name)
        return parts.bounded(name, known)

    refusals: "list[AfterRefusal]" = []
    known = expected_item_failure(resolved, _ITEM)
    declared = None if known is None else known.raises
    by_session = resolved.entry == SESSION
    async with closed_beside(opened(resolved), label, declared=declared) as host:
        targets = named_targets(resolved)
        async with _handle(host, resolved) as session, setup_host(host, resolved) as setup:
            await prove_accounts(setup, resolved)
            for target in targets:
                for road in user_roads(resolved, host, target):
                    got = await ask(host, resolved, road, whoami, session=session)
                    with part(f"{target.user}/{road.name}/is-user"):
                        judge_owed(got, Answer(target.user), label, f"{road.name} {target.user}")

            if not by_session and asks_the_login(resolved):
                assert resolved.login is not None
                got = await ask(host, resolved, Road(NONE), whoami)
                with part("login/is-user"):
                    judge_owed(got, Answer(resolved.login), label, "a call naming no user")

            if not by_session and asks_the_path(resolved):
                got = await ask(host, resolved, Road(NONE), ancestry_command(resolved))
                with part("login/path"):
                    judge_path(got, resolved, label)

            second = None if by_session else second_user_target(resolved)
            if second is not None and honours_user(host) and honours_sudo(host):
                owed, got = await ask_sudo_user(host, resolved, second, label)
                name = "refused" if isinstance(owed, Denied) else "is-root"
                with part(f"{second.user}/sudo/{name}"):
                    judge_owed(got, owed, label, f"sudo=True, user={second.user}")

            root = None if by_session else root_target(resolved)
            if root is not None:
                if honours_user(host) and resolved.root_by_name:
                    got = await ask(host, resolved, Road(USER, ROOT_LOGIN), whoami)
                    with part("root/user/is-user"):
                        judge_owed(got, Answer(ROOT_LOGIN), label, "user=root")
                if honours_sudo(host):
                    owed, got = await ask_login_sudo(host, resolved, label)
                    with part("root/sudo/is-user"):
                        judge_owed(got, owed, label, "sudo=True")
            elif not by_session and (denied := login_sudo_refused(resolved, host)) is not None:
                got = await ask(
                    host, resolved, Road(SUDO, sudo=True), whoami, owed_error=owed_refusal(denied)
                )
                with part("login/sudo/refused"):
                    judge_owed(got, denied, label, "sudo=True by the login")

            if proves_files(resolved):
                await _ask_files(host, resolved, setup, remote_scratch, session, part, label)
        # LAST, outside every fixture: a refusal may leave the session at a prompt.
        if honours_user(host):
            for call in refused_calls(resolved):
                refusals.append(await ask_refused(host, resolved, call, part, label))
                if refusals[-1].fault is not None:
                    break  # finish reports it; nothing more is asked of a device left so.
        # Judged before the host is closed, so a fault closing it never replaces this.
        if reaches_only_the_login(resolved):
            assert asked == ["login/is-user"], f"{label}: asked {asked}"
            note_observable(ONLY_THE_LOGIN)
        finish(resolved, parts, refusals, label)


@dataclasses.dataclass(frozen=True)
class RefusedCall:
    """A call that is refused: down which road, by what, and how a filed defect answers it."""

    road: Road
    refusal: Refusal
    """What the call owes."""

    defect: "Refusal | None" = None
    """What otto does today in its place; ``None`` where the call is refused as owed. Only
    that is recorded under the part's own name."""

    @property
    def prefix(self) -> str:
        """The parts' name prefix: ``<user>/<road>``."""
        return f"{self.road.user}/{self.road.name}"


def refused_calls(resolved: ResolvedCell) -> "list[RefusedCall]":
    """THE ONE TABLE of the calls the item makes to be refused, in order: each road to each
    login the server refuses. None on the ``session`` item, whose handle is its second user's."""
    if resolved.entry == SESSION:
        return []
    calls = []
    for target in server_refused_targets(resolved):
        refusal = server_refusal(resolved, target.user)
        for name in NAMED_ROADS:
            defect = switch_tried(target.user) if types_a_switch(resolved, name) else None
            calls.append(RefusedCall(Road(name, target.user), refusal, defect))
    return calls


ROOT_CALL = RefusedCall(Road(USER, ROOT_LOGIN), ROOT_BY_NAME_REFUSED)
"""``user="root"`` where the cell cannot name root, the one call of its own row."""


async def ask_refused(
    host: BaseHost,
    resolved: ResolvedCell,
    call: RefusedCall,
    part: "Callable[..., Any]",
    label: str,
) -> AfterRefusal:
    """Both parts of *call*, made with the call after it in the one sequence every refused
    call takes (:func:`~tests.conformance._identity.after_refusal`).

    The second part asks only that the next call answered in time: who it answered as is
    :func:`finish`'s to judge, outside every part, so a wrong identity is never a known
    defect's timeout.
    """
    whoami, road = whoami_command(resolved), call.road
    seen = await after_refusal(
        host, resolved, lambda: ask(host, resolved, road, whoami, owed_error=call.refusal)
    )
    known = call.defect is None or any(one.matches(seen.got) for one in (call.refusal, call.defect))
    with part(f"{call.prefix}/{REFUSED_CASE}", known):
        judge_refusal(seen.got, call.refusal, label, f"{road.name} {road.user}")
    with part(f"{call.prefix}/{ANSWERS_CASE}"):
        judge_then_answers(seen.after, label)
    return seen


def finish(
    resolved: ResolvedCell, parts: Parts, refusals: "list[AfterRefusal]", label: str
) -> None:
    """Raise the item's failure, if any: the body's, then a recovery fault beside it.

    The body's failure is the parts that failed and the first follow-up that answered
    as someone other than the login (:func:`judge_follow_up_user`); the two
    together raise as neither alone, so the declared failure never absorbs a
    wrong identity. A fault leaving the device as found, after which nothing more
    was asked, is raised with whatever failed before it, as a plain failure
    that no expected one absorbs.
    """
    body: "BaseException | None" = None
    try:
        parts.finish()
    except AssertionError as failed:
        body = failed
    try:
        for seen in refusals:
            judge_follow_up_user(seen.after, resolved, label)
    except AssertionError as wrong:
        body = wrong if body is None else AssertionError(f"{wrong}\n{body}")
    for fault in (seen.fault for seen in refusals if seen.fault is not None):
        said = f"leaving the device as found failed: {fault!r}"
        joined = AssertionError(f"{label}: {said}" if body is None else f"{body}\nand {said}")
        joined.__cause__ = fault
        body = joined
    if body is not None:
        raise body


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
    if is_leg(resolved) and resolved.entry != SESSION:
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
        if passes_through_another(resolved, target)
        for road in user_roads(resolved, host, target)
    ]
    for via in dict.fromkeys(target.via for target, _ in vias):
        assert via is not None
        roads = [(f"{t.user}/{r.name}/denied-via", r) for t, r in vias if t.via == via]
        file, refused, allowed = await _denied_reads(
            host, resolved, setup, scratch, via, roads, session
        )
        _judge_denied_into(part, label, file, refused, allowed)

    if resolved.entry != SESSION and root_target(resolved) is not None:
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
            judge_denied(got, allowed[name], file, label, name)


def judge_denied(refused: Got, allowed: Got, file: OwnedFile, label: str, what: str) -> None:
    """*file* was refused at mode 600 and read at mode 644, down one road: THE ONE JUDGE of the
    pair, the item's and its control's."""
    judge_refused(refused, file, label, f"{what}, at mode 600")
    judge_read(allowed, file, label, f"{what}, at mode 644")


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


@pytest.mark.entries("run", "exec", "session")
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
    refused. On the ``session`` item, the same first two on a handle switched to
    the second user, beside one that is not switched. ``sudo=True`` with the
    second user, and by a login that may not sudo: the judge passes the
    cell's answer; for a root answer it refuses another
    ``SUDO_USER`` (or another user) and that answer offered as a refusal; for
    a refusal it refuses a success and the refusal naming another account.
    The judge of a declared login's refusal by its server, and those of the call after it, are
    offered values alone (:func:`~tests.conformance._identity.wrong_server_refusals`,
    :func:`wrong_follow_ups`). No
    product is patched.
    """
    resolved = resolved_cell
    label = cell_label(resolved)
    whoami = whoami_command(resolved)
    target = next(iter(named_targets(resolved)), None)
    wrong: "dict[str, Callable[[], None]]" = {}
    async with (
        closed_beside(opened(resolved), label) as host,
        setup_host(host, resolved) as setup,
    ):
        assert honours_user(host), f"{label}: the host refuses user="
        if resolved.entry == SESSION:
            wrong |= await _control_handle(host, resolved, setup, remote_scratch, label)
            passed = await passing_directions(wrong)
            assert not passed, f"{label}: the judges passed {passed}"
            return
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
        for refused in server_refused_targets(resolved):
            wrong |= wrong_server_refusals(server_refusal(resolved, refused.user), label)
            wrong |= wrong_follow_ups(resolved, label)
    passed = await passing_directions(wrong)
    assert not passed, f"{label}: the judges passed {passed}"


async def _control_path(
    host: BaseHost, resolved: ResolvedCell, label: str
) -> "dict[str, Callable[[], None]]":
    """The path judge passes the leg's walk and refuses each wrong one made from it
    (:func:`~tests.conformance._identity.wrong_walks`)."""
    got = await ask(host, resolved, Road(NONE), ancestry_command(resolved))
    judge_path(got, resolved, label)
    assert isinstance(got, CommandResult)
    return wrong_walks(got, resolved, lambda walk: judge_path(walk, resolved, label))


async def _control_handle(
    host: BaseHost, resolved: ResolvedCell, setup: BaseHost, scratch: Path, label: str
) -> "dict[str, Callable[[], None]]":
    """The ``session`` item's judges on its own handle, and on one that was never switched,
    whose who-am-I is the login's."""
    whoami, user = whoami_command(resolved), resolved.switch_user
    assert user is not None
    async with host.open_session(f"{SESSION_NAME}-login") as plain:
        login = await run_on_handle(plain, resolved, whoami)
    async with _handle(host, resolved) as session:
        road = Road(HANDLE, user)
        own = await ask(host, resolved, road, whoami, session=session)
        judge_owed(own, Answer(user), label, "the honest who-am-I")
        wrong: "dict[str, Callable[[], None]]" = {
            "the who-am-I of a handle not switched": lambda: judge_owed(
                login, Answer(user), label, "control"
            )
        }
        second = second_user_target(resolved)
        if second is not None and proves_files(resolved, second):
            wrong |= await _control_files(host, resolved, setup, scratch, road, label, session)
    return wrong


async def _control_files(
    host: BaseHost,
    resolved: ResolvedCell,
    setup: BaseHost,
    scratch: Path,
    road: Road,
    label: str,
    session: Any = None,
) -> "dict[str, Callable[[], None]]":
    """The denial and read judges, honest and wrong, on a mode-600 file of the login's."""
    assert resolved.login is not None
    wrong: "dict[str, Callable[[], None]]" = {}
    words = resolved.vocabulary
    async with owned_file(setup, resolved, scratch, owner=resolved.login) as file:
        read = read_command(words, file.path)
        denied = await ask(host, resolved, road, read, session=session)
        absent = scratch / f"{fresh_token()}.absent"
        never = await ask(host, resolved, road, read_command(words, absent), session=session)
        await opened_up(setup, resolved, file)
        allowed = await ask(host, resolved, road, read, session=session)
    judge_denied(denied, allowed, file, label, "the honest road")
    assert isinstance(denied, CommandResult)
    assert isinstance(allowed, CommandResult)
    timed_out = dataclasses.replace(denied, timed_out=True)
    succeeded = dataclasses.replace(denied, retcode=0)
    late = dataclasses.replace(allowed, timed_out=True)
    failed = dataclasses.replace(allowed, retcode=1)
    other = dataclasses.replace(allowed, output=f"{file.token}-not")
    shown = dataclasses.replace(denied, output=f"{denied.output}\n{file.token}")
    elsewhere = dataclasses.replace(
        denied, output=denied.output.replace(str(file.path), str(absent))
    )
    wrong |= {
        "a refusal that timed out": lambda: judge_denied(timed_out, allowed, file, label, "c"),
        "a refusal with status 0": lambda: judge_denied(succeeded, allowed, file, label, "c"),
        "a refusal showing the token": lambda: judge_denied(shown, allowed, file, label, "c"),
        "a refusal of another path": lambda: judge_denied(elsewhere, allowed, file, label, "c"),
        "a path that never existed": lambda: judge_denied(never, allowed, file, label, "c"),
        "a file the user could already read": lambda: judge_denied(
            allowed, allowed, file, label, "c"
        ),
        "a refusal offered as a read": lambda: judge_denied(denied, denied, file, label, "c"),
        "a read that timed out": lambda: judge_denied(denied, late, file, label, "c"),
        "a read with a failed status": lambda: judge_denied(denied, failed, file, label, "c"),
        "a read of another token": lambda: judge_denied(denied, other, file, label, "c"),
    }
    if session is None and root_target(resolved) is not None:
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


async def control_root_refusal(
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
    sentence in an error of another class, the sentence about another account,
    and the right account named outside the sentence. The follow-up judges are offered values.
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
    other_class = RuntimeError(str(refusal))
    another = LoginProxyError(naming_another(str(refusal), ROOT_LOGIN))
    misplaced = LoginProxyError(
        f"{ROOT_LOGIN}" + naming_another(ROOT_BY_NAME_REFUSED.spoken(""), ROOT_LOGIN)
    )
    judge_owed(success, Answer(ROOT_LOGIN), label, "root's answer")
    return wrong_follow_ups(resolved, label) | {
        "a success offered as the refusal": lambda: judge_refusal(
            success, ROOT_BY_NAME_REFUSED, label, "c"
        ),
        "another LoginProxyError offered as the refusal": lambda: judge_refusal(
            again, ROOT_BY_NAME_REFUSED, label, "c"
        ),
        "the refusal in an error of another class": lambda: judge_refusal(
            other_class, ROOT_BY_NAME_REFUSED, label, "c"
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
    }


def wrong_follow_ups(resolved: ResolvedCell, label: str) -> "dict[str, Callable[[], None]]":
    """The judges of the call after a refused one: what each must take is checked here, and
    the values each must refuse are returned."""
    whoami, login = whoami_command(resolved), resolved.login or ""
    answers = CommandResult(status=Status.Success, output=login, command=whoami, retcode=0)
    timed_out = timed_out_follow_up(whoami)
    lost = never_ran_result(whoami)
    as_root = dataclasses.replace(answers, output=ROOT_LOGIN)
    root_then_lost = timed_out_follow_up(whoami, ROOT_LOGIN)
    other_then_lost = timed_out_follow_up(whoami, REFUSED_USER)
    judge_then_answers(answers, label)
    judge_follow_up_user(answers, resolved, label)
    judge_follow_up_user(timed_out, resolved, label)
    judge_follow_up_user(lost, resolved, f"{label}: never ran")
    judge_follow_up_user(
        timed_out_follow_up(whoami, "Password: "), resolved, f"{label}: at a prompt"
    )
    return {
        "a follow-up that timed out": lambda: judge_then_answers(timed_out, label),
        "a follow-up that never ran": lambda: judge_then_answers(lost, label),
        "a follow-up that never ran, with root printed": lambda: judge_follow_up_user(
            dataclasses.replace(lost, output=f"{lost.output}\n{ROOT_LOGIN}"), resolved, label
        ),
        "a follow-up answering as root": lambda: judge_follow_up_user(as_root, resolved, label),
        "a follow-up that printed root, then timed out": lambda: judge_follow_up_user(
            root_then_lost, resolved, label
        ),
        "a follow-up that printed an undeclared user, then timed out": lambda: judge_follow_up_user(
            other_then_lost, resolved, label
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
