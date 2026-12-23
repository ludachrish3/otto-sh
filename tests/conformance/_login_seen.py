"""What a ``login`` did, seen on its terminal, and the judges of it.

Shared by the contracts that ask who a person is once logged in: the command line's login
(``test_identity_login_contract.py``) and the library's
(``test_identity_login_library_contract.py``). The login itself is driven by
``tests/conformance/_login_session.py`` on the capture of
``tests/conformance/_login_capture.py``. Here is what is recorded of it
(:class:`LoginSeen`), how it is made and left (:func:`enter_and_ask`,
:func:`left_by_exit`, :func:`seen_to_its_end`), how the cell's own shell prompt is read off
the terminal (:func:`prompt_ends`), the judges both contracts use, the way out a filed
defect takes (:func:`known_drop`), and the wrong ways out their controls offer
(:func:`wrong_ways_out`).
"""

import contextlib
import dataclasses
import logging
import re
import time
from collections.abc import Callable, Iterator, Mapping
from typing import Protocol

from otto.host.identity import ROOT_LOGIN
from otto.result import CommandResult
from otto.utils import WaitTimeoutError, strip_escape_sequences, wait_for
from tests.conformance import _vocabulary
from tests.conformance._identity import judge_owed
from tests.conformance._login_capture import LoginCapture
from tests.conformance._login_session import (
    ANSWER_S,
    END_S,
    PROMPT_DRAWN,
    QUIET_S,
    decoded,
    enter,
    leave,
    prompt_settled,
    shown_text,
    typed_value,
)
from tests.conformance._options import Answer
from tests.conformance._parts import Parts, PartsFailed
from tests.conformance._resolved import ResolvedCell
from tests.conformance._sample import cell_label
from tests.e2e.host._pty_driver import DISCONNECTED

_LOG = logging.getLogger(__name__)

_ECHOED_EXIT = re.compile(r"\bexit[ \t]*\r?\n")
"""``exit`` echoed back on its own line: the remote shell received it. Every login cell's
terminal echoes what is typed (its shell's line editor, or the tty)."""


_BESIDE_A_PROMPT = re.compile(r"\x1b\[(?:\?2004[hl]|6n)")
"""The escapes a measured shell sends beside its prompt: bracketed paste on and off
(``ESC[?2004h``, ``ESC[?2004l``, bash) and the cursor query (``ESC[6n``, BusyBox ash). A
prompt drawn with any other escape (a colour, a window title) needs a new measured entry
here."""


#: otto's closing notice as a login prints it once the bridge has closed.
CLOSING_NOTICE = f"{DISCONNECTED.decode()} host.\r\n"


IS_USER, LEFT = "is-user", "left"
"""The kinds of part both contracts judge a login in: who it is, and its way out with
``exit``. :func:`part_name` makes a part's name of one."""


class Prefixed(Protocol):
    """A login a contract makes, whose parts share a name prefix."""

    @property
    def prefix(self) -> str:
        """The parts' name prefix."""
        ...


def part_name(login: Prefixed, kind: str) -> str:
    """THE ONE NAMING of *login*'s part of *kind*: ``<prefix>/<kind>``."""
    return f"{login.prefix}/{kind}"


@dataclasses.dataclass(frozen=True)
class Ending:
    """How a login that did not end as owed was brought to an end."""

    code: "int | None"
    """The child's exit status, or ``None`` where it did not end."""

    escaped: bool
    """Whether otto's escape was used."""

    fault: "str | None" = None
    """Why otto's escape did not end it, where it did not."""


@dataclasses.dataclass(frozen=True)
class Left:
    """How a login left with ``exit`` ended."""

    ready: bool
    """Whether the last command's prompt settled before ``exit`` was typed; where it did
    not (the login ended, or never drew one), ``exit`` was not typed."""

    ended: bool
    """Whether the terminal reached end of file and the child ended within :data:`END_S`."""

    code: "int | None"
    """The child's exit status, where it ended."""

    after: str
    """What the terminal showed after ``exit`` was typed."""

    dropped: bool = False
    """Whether a live shell prompt settled at the end of the terminal after ``exit``, before
    any end: a shell took the terminal back."""

    account: "str | None" = None
    """The account that prompt names, where the cell's prompt names one."""

    fallback: "Ending | None" = None
    """How otto's escape then ended a login ``exit`` did not; ``None`` where ``exit`` did,
    or was not typed."""


@dataclasses.dataclass(frozen=True)
class LoginSeen:
    """THE ONE RECORD of what a login did: whether it opened, its answers, and how it ended.

    The judges, the readings of a filed defect and a console line's recovery all read it.
    """

    entered: bool
    """Whether the bridge's banner and a prompt appeared."""

    code: "int | None"
    """The child's exit status once it ended; ``None`` where it did not."""

    terminal: str
    """What the terminal showed, decoded; where a password prompt was waited for, as it
    stood once it settled, or when the wait ran out."""

    whoami: "CommandResult | None" = None
    """The who-am-I command's value, where the login opened."""

    refused_read: "CommandResult | None" = None
    """The read of the mode-600 file, where asked."""

    allowed_read: "CommandResult | None" = None
    """The read of the mode-644 file, where asked."""

    walked: "CommandResult | None" = None
    """The accounts on the session's own process ancestry, where asked."""

    left: "Left | None" = None
    """How the login ended after ``exit``, where it was left so."""

    leave_fault: "str | None" = None
    """Why leaving an opened login with otto's escape failed, where it did."""

    escaped: bool = False
    """Whether otto's escape ended the login, rather than the login ending itself."""

    settled: bool = False
    """Whether ``su``'s password prompt settled at the end of the terminal, where waited for."""

    end_fault: "str | None" = None
    """Why the capture could not end the child once the login was left, where it could not."""


def shell_prompt(resolved: ResolvedCell) -> "re.Pattern[str]":
    """The cell's own shell prompt at the end of a text: its vocabulary's measured shape
    (``shell_prompt_pattern``), else a prompt character ending it."""
    return _vocabulary.prompt_pattern(resolved.vocabulary, fallback=PROMPT_DRAWN.pattern.decode())


def prompt_ends(resolved: ResolvedCell, text: str) -> "re.Match[str] | None":
    """THE ONE READING of "a prompt of this cell ends *text*": the cell's shape
    (:func:`shell_prompt`) searched in *text* with only the escapes these cells' shells send
    beside a real prompt removed (:data:`_BESIDE_A_PROMPT`: bash's bracketed paste before
    it, ash's cursor query after it). Every other escape stays, so a lookalike such as
    ``~$ `` before a colour reset is not read as a prompt."""
    return shell_prompt(resolved).search(_BESIDE_A_PROMPT.sub("", text))


def prompt_names_account(resolved: ResolvedCell) -> bool:
    """THE ONE DECISION of whether the cell's shell prompt names its account, as its vocabulary
    declares it: its measured shape (``shell_prompt_pattern``) has an ``account`` group."""
    return "account" in shell_prompt(resolved).groupindex


def cell_prompt(resolved: ResolvedCell, account: str) -> str:
    """A shell prompt of the cell's own measured shape (:func:`shell_prompt`) for *account*:
    ``<account>@host:~$ `` where the shape names its account
    (:func:`prompt_names_account`), else the anonymous ``~ # `` and the cursor query BusyBox
    sends after it (``ESC[6n``). THE ONE RENDERING of a
    prompt in a wrong offer or a scripted transcript, so each is a state this cell could
    show; the shape is checked to match it."""
    text = f"{account}@host:~$ " if prompt_names_account(resolved) else "~ # \x1b[6n"
    assert prompt_ends(resolved, text), (
        f"{cell_label(resolved)}: {text!r} is not a prompt of this cell's shape"
    )
    return text


def prompt_account(resolved: ResolvedCell, text: str) -> "str | None":
    """The account the cell's prompt ending *text* names, or ``None`` where it names none or
    no prompt ends *text*. Read through :func:`prompt_ends`: a console's shell switches
    bracketed paste on (``ESC[?2004h``) straight before its prompt, and the account is the
    prompt's, not the escape's."""
    if not prompt_names_account(resolved):
        return None
    match = prompt_ends(resolved, text)
    return match.group("account") if match is not None else None


def drawn_after_exit(resolved: ResolvedCell, after: str) -> bool:
    """Whether the remote output after ``exit``, up to otto's closing notice
    (:data:`~tests.e2e.host._pty_driver.DISCONNECTED`), ends in the cell's shell prompt: a
    shell took the terminal back, wherever otto's notice then follows it. Only its end is
    read, so a logout's own lines are not a prompt."""
    remote = after.split(DISCONNECTED.decode(), 1)[0]
    return prompt_ends(resolved, remote) is not None


def left_anyway(capture: LoginCapture, resolved: ResolvedCell) -> Ending:
    """Leave a login that did not end on its own with otto's escape; a status of ``None``
    and the fault where that failed too, which the capture's own leave then handles."""
    try:
        return Ending(code=leave(capture, resolved), escaped=True)
    except AssertionError as fault:
        return Ending(code=None, escaped=True, fault=str(fault))


def ended_or_left(capture: LoginCapture, resolved: ResolvedCell) -> Ending:
    """THE ONE TEARDOWN of a login that did not open as owed: the child's status once its
    terminal closes, else otto's escape (:func:`left_anyway`)."""
    try:
        return Ending(code=capture.finish(END_S), escaped=False)
    except TimeoutError:
        return left_anyway(capture, resolved)


def left_by_exit(capture: LoginCapture, resolved: ResolvedCell) -> Left:
    """Let the last command's prompt settle, type ``exit``, and wait for the terminal's end or
    a live shell prompt at its end, whichever comes.

    The end has the whole shared allowance (:data:`END_S`). A prompt of the
    cell's own shape (:func:`shell_prompt`) at the end of the terminal that
    stays quiet for :data:`QUIET_S` means a shell took the terminal back: the
    login is then left with otto's escape at once. How that escape ended it is
    kept (:attr:`Left.fallback`).
    """
    try:
        prompt_settled(capture, time.monotonic() + ANSWER_S)
    except TimeoutError:
        shown = decoded(capture.terminal)
        ending = ended_or_left(capture, resolved)
        return Left(ready=False, ended=ending.code is not None, code=ending.code, after=shown)
    before = len(capture.terminal)
    capture.sendline("exit")
    ended: "list[int]" = []

    def after() -> str:
        return decoded(capture.terminal[before:])

    def ended_or_dropped() -> bool:
        size = len(capture.terminal)
        try:
            ended.append(capture.finish(QUIET_S))
        except TimeoutError:
            return len(capture.terminal) == size and prompt_ends(resolved, after()) is not None
        return True

    try:
        wait_for(ended_or_dropped, END_S, interval=0, on_timeout="no end and no prompt")
    except WaitTimeoutError:
        shown = after()
        fallback = left_anyway(capture, resolved)
        return Left(ready=True, ended=False, code=None, after=shown, fallback=fallback)
    if ended:
        return Left(ready=True, ended=True, code=ended[0], after=after())
    shown = after()
    fallback = left_anyway(capture, resolved)
    return Left(
        ready=True,
        ended=False,
        code=None,
        after=shown,
        dropped=True,
        account=prompt_account(resolved, shown),
        fallback=fallback,
    )


#: How otto's escape ends a login that is still whole.
ESCAPE_ENDED = Ending(code=0, escaped=True)


def dropped_left(resolved: ResolvedCell, account: str, *, fallback: Ending = ESCAPE_ENDED) -> Left:
    """THE ONE BUILDER of a drop, for a wrong offer or a scripted login: ``exit`` typed at a
    settled prompt logged out and a prompt of *account*'s in the cell's own shape
    (:func:`cell_prompt`) took the terminal back; otto's escape then ended it as *fallback*."""
    after = f"exit\r\nlogout\r\n{cell_prompt(resolved, account)}"
    return Left(
        ready=True,
        ended=False,
        code=None,
        after=after,
        dropped=True,
        account=prompt_account(resolved, after),
        fallback=fallback,
    )


def way_out_owed(switched_from: "str | None") -> bool:
    """THE ONE RULE of which login owes its way out with ``exit``: one reached by a switch
    typed from an account that is not root, which a person ends with ``exit`` and which must
    not drop them to that account's shell. *switched_from* is that account; ``None`` for a
    login reached by no switch."""
    return switched_from is not None and switched_from != ROOT_LOGIN


def enter_and_ask(
    capture: LoginCapture, resolved: ResolvedCell, typed: "Mapping[str, str]", *, by_exit: bool
) -> LoginSeen:
    """THE ONE LIFE of a login owed a shell, on *capture* (already started): enter it, type
    each command of *typed* in order, and leave it with ``exit`` (*by_exit*) or otto's
    escape.

    *typed* maps a field of :class:`LoginSeen` to the command whose value it holds. A login
    that never opens is seen ended: the child's status once the terminal closes.
    """
    try:
        enter(capture, resolved)
    except AssertionError:
        ending = ended_or_left(capture, resolved)
        terminal = decoded(capture.terminal)
        return LoginSeen(entered=False, code=ending.code, terminal=terminal, escaped=ending.escaped)
    values = {name: typed_value(capture, command) for name, command in typed.items()}
    left = leave_fault = None
    if by_exit:
        left = left_by_exit(capture, resolved)
        code, escaped = left.code, not left.ended or not left.ready
    else:
        ending = left_anyway(capture, resolved)
        code, escaped, leave_fault = ending.code, ending.escaped, ending.fault
    seen = LoginSeen(
        entered=True,
        code=code,
        terminal=decoded(capture.terminal),
        left=left,
        leave_fault=leave_fault,
        escaped=escaped,
    )
    return dataclasses.replace(seen, **values)


def seen_to_its_end(capture: LoginCapture, log_in: "Callable[[], LoginSeen]") -> LoginSeen:
    """What *log_in* sees on *capture*, started for it and closed after it. The capture's own
    end, its timeout included, is recorded (``end_fault``) for the judges."""
    seen: "LoginSeen | None" = None
    try:
        with capture:
            seen = log_in()
    except TimeoutError as error:
        if seen is None:
            seen = LoginSeen(entered=False, code=None, terminal=decoded(capture.terminal))
        seen = dataclasses.replace(seen, end_fault=str(error))
    return seen


def judge_entered_as(seen: LoginSeen, user: str, label: str, what: str) -> None:
    """The login opened a shell whose who-am-I answers exactly *user*; leaving it raised no
    fault, the capture ended, and, where it was left by otto's escape with no ``exit`` owed,
    otto exited 0."""
    assert seen.entered, f"{label}: {what} opened no shell; the terminal showed {seen.terminal!r}"
    assert seen.whoami is not None, f"{label}: {what}: no who-am-I was asked"
    judge_owed(seen.whoami, Answer(user), label, what)
    assert seen.leave_fault is None, f"{label}: {what}: leaving it failed: {seen.leave_fault}"
    assert seen.end_fault is None, f"{label}: {what}: the login did not end: {seen.end_fault}"
    if seen.left is None:
        assert seen.code == 0, f"{label}: {what}: left by otto's escape, otto ended {seen.code}"


def judge_left(resolved: ResolvedCell, seen: LoginSeen, label: str, what: str) -> None:
    """``exit`` was typed at a settled prompt and echoed back (the remote shell received it),
    the terminal then reached its end, otto exited 0, and the remote output before otto's
    closing notice did not end in a shell prompt (:func:`drawn_after_exit`)."""
    left = seen.left
    assert left is not None, f"{label}: {what} was not left with exit"
    assert left.ready, (
        f"{label}: {what}: no prompt settled before exit could be typed; the terminal "
        f"showed: {shown_text(left.after)}"
    )
    assert exit_echoed(left), (
        f"{label}: {what}: the shell never echoed the exit typed to it: {shown_text(left.after)}"
    )
    assert left.ended, (
        f"{label}: {what}: after exit the login had not ended; the terminal "
        f"showed after exit: {shown_text(left.after)}; left by otto's escape: {left.fallback}"
    )
    assert left.code == 0, f"{label}: {what}: after exit otto ended with status {left.code}"
    assert not drawn_after_exit(resolved, left.after), (
        f"{label}: {what}: a shell prompt was drawn after exit: {shown_text(left.after)}"
    )
    assert seen.end_fault is None, f"{label}: {what}: the login did not end: {seen.end_fault}"


def passes(judge: "Callable[[], None]") -> bool:
    """Whether *judge* passes."""
    try:
        judge()
    except AssertionError:
        return False
    return True


def exit_echoed(left: Left) -> bool:
    """Whether the shell echoed the ``exit`` typed to it (:data:`_ECHOED_EXIT`): the remote
    shell received it. Read by :func:`judge_left` and :func:`known_drop` alike."""
    return _ECHOED_EXIT.search(strip_escape_sequences(left.after)) is not None


def known_drop(resolved: ResolvedCell, switched_from: "str | None", seen: LoginSeen) -> bool:
    """Whether *seen*'s way out is the filed defect
    (:data:`~tests.conformance._known_failure.LEFT_LOGIN_ISSUE`): ``exit`` typed at a settled
    prompt, and a live prompt took the terminal back with the login still open, which otto's
    escape then ended with status 0; on a cell whose prompt names its account
    (:func:`prompt_names_account`), *switched_from*, the account the last switch was typed
    from. A login the escape could not end, or that ended non-zero, is another failure."""
    left = seen.left
    if left is None or not left.ready or not exit_echoed(left) or not left.dropped or left.ended:
        return False
    if left.fallback != ESCAPE_ENDED or seen.end_fault is not None:
        return False
    return not prompt_names_account(resolved) or left.account == switched_from


@contextlib.contextmanager
def reported_beside(found: "list[str]", parts: "Parts | None" = None) -> "Iterator[None]":
    """Where the block raises, log what was gathered so far beside it (*found*, and *parts*'
    failures), so the raised failure stays primary and nothing gathered is lost."""
    try:
        yield
    except BaseException:
        gathered = list(found)
        if parts is not None:
            try:
                parts.finish()
            except PartsFailed as failed:
                gathered.append(str(failed))
        if gathered:
            _LOG.error("gathered before the failure: %s", "\n".join(gathered))
        raise


def wrong_ways_out(
    resolved: ResolvedCell, seen: LoginSeen, dropped_to: str
) -> "dict[str, Callable[[], None]]":
    """The way-out judge (:func:`judge_left`) on the states a login can end in: the honest
    one passes here, and the wrong ones are returned.

    One differs from the honest exit in one fact alone for each of the judge's assertions, so
    that assertion alone refuses it. The drop to *dropped_to*'s shell is offered whole, as the
    product makes it (:func:`dropped_left`): several assertions refuse it. Two are judge
    proofs only, states no login produces: the one whose capture could not end, a fault of
    the suite's own capture, and the one still open after ``exit`` with a status of 0.
    *seen* is an honest login that ended, as both controls judge it
    (:func:`judge_entered_as`) before offering it here.
    """
    label = cell_label(resolved)
    ended = Left(ready=True, ended=True, code=0, after=f"exit\r\nlogout\r\n{CLOSING_NOTICE}")
    honest = dataclasses.replace(seen, left=ended)
    judge_left(resolved, honest, label, "an honest exit")

    def refused(left: Left) -> "Callable[[], None]":
        offered = dataclasses.replace(seen, left=left)
        return lambda: judge_left(resolved, offered, label, "c")

    prompt_first = f"exit\r\nlogout\r\n{cell_prompt(resolved, dropped_to)}{CLOSING_NOTICE}"
    stuck = dataclasses.replace(honest, end_fault="the child had not ended after 10.0s")
    return {
        "exit typed with no prompt settled": refused(dataclasses.replace(ended, ready=False)),
        "a closing notice with no exit echoed": refused(
            dataclasses.replace(ended, after=CLOSING_NOTICE)
        ),
        "a login still open after exit": refused(dataclasses.replace(ended, ended=False)),
        "a login that ended non-zero after exit": refused(dataclasses.replace(ended, code=1)),
        "a shell prompt before otto's closing notice": refused(
            dataclasses.replace(ended, after=prompt_first)
        ),
        "an exit whose capture could not end": lambda: judge_left(resolved, stuck, label, "c"),
        f"a drop to {dropped_to}'s shell after exit": refused(dropped_left(resolved, dropped_to)),
    }
