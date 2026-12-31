"""What a ``login`` did, seen on its terminal, and the judges of it.

Shared by the contracts that ask who a person is once logged in: the command line's login
(``test_identity_login_contract.py``) and the library's
(``test_identity_login_library_contract.py``). The login itself is driven by
``tests/conformance/_login_session.py`` on the capture of
``tests/conformance/_login_capture.py``. Here is what is recorded of it
(:class:`LoginSeen`), what is read off its terminal (otto's banner, the accounts it names as a
switch's target), how it is made and left (:func:`enter_and_ask`,
:func:`left_by_exit`, :func:`seen_to_its_end`), how the cell's own shell prompt is read off
the terminal (:func:`prompt_ends`), the judges both contracts use, the way out a filed
defect takes (:func:`known_drop`), and the wrong ways out their controls offer
(:func:`wrong_ways_out`).
"""

import contextlib
import dataclasses
import enum
import linecache
import logging
import re
import time
from collections.abc import Callable, Iterator, Mapping
from typing import Protocol

from otto.host.identity import ROOT_LOGIN
from otto.host.login_proxy import LoginProxyError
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
    Reply,
    decoded,
    enter,
    leave,
    prompt_settled,
    replied,
    shown_text,
    typed_value,
)
from tests.conformance._options import (
    NAME,
    REFUSED_USER,
    Answer,
    ServerRefusal,
    fell_back,
    fresh_token,
    naming_another,
)
from tests.conformance._parts import Parts, passes
from tests.conformance._resolved import ResolvedCell
from tests.conformance._sample import cell_label
from tests.e2e.host._pty_driver import BANNER, DISCONNECTED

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


IS_USER, LEFT, REFUSED = "is-user", "left", "refused"
"""The kinds of part both contracts judge a login in: who it is, its way out with ``exit``,
and the refusal of one otto does not make. :func:`part_name` makes a part's name of one."""


@dataclasses.dataclass(frozen=True)
class RefusedLogin:
    """What a login naming a user the server refuses owes: the denial of a login made as them
    (:func:`~tests.conformance._identity.server_refusal`), with no switch started for the
    person to answer."""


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

    answered: bool = False
    """Whether the shell printed a fresh word typed to it, where that was asked
    (:func:`enter_and_answer`)."""

    echoed: bool = False
    """Whether that word's keys were shown as they were typed, before the shell's answer
    (:attr:`~tests.conformance._login_session.Reply.echoed`)."""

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


_PROXYING = re.compile(r"\[otto\] proxying to ([\w.-]+)\.\.\.")
"""otto's own line naming the account a login proxy switches to."""

_SU_LINE = re.compile(r"\bsu\b((?:[ \t]+\S+)*)[ \t]*\r?$", re.MULTILINE)
"""A ``su`` command line echoed on the terminal, its arguments captured."""


def banner_at(text: str) -> int:
    """THE ONE READING of where otto's banner (:data:`~tests.e2e.host._pty_driver.BANNER`)
    starts in *text*; ``-1`` where it never showed."""
    return text.find(BANNER.decode())


def banner_shown(text: str) -> bool:
    """Whether otto's banner is in *text* (:func:`banner_at`): the bridge opened."""
    return banner_at(text) >= 0


def proxying_to(terminal: str) -> "list[str]":
    """The accounts otto's proxying line names on *terminal*, wherever it is and however it was
    folded: all of what was shown is read, with nothing dropped but its escape sequences."""
    unfolded = " ".join(strip_escape_sequences(terminal).split())
    return [match.group(1) for match in _PROXYING.finditer(unfolded)]


def switch_targets(terminal: str) -> "list[str]":
    """The accounts *terminal* names as a switch's target, wherever it does: otto's proxying
    line (:func:`proxying_to`), and each ``su`` line echoed (its first argument that is not an
    option, or root where it has none). Read with terminal escape sequences removed."""
    text = strip_escape_sequences(terminal)
    named = proxying_to(terminal)
    for match in _SU_LINE.finditer(text):
        words = [word for word in match.group(1).split() if not word.startswith("-")]
        named.append(words[0] if words else ROOT_LOGIN)
    return named


_OUTPUT_DIRECTORY = re.compile(r"\n+Output directory: [^\n]+\s*\Z")
"""The line the command line ends a run with, whatever it raised."""


def last_words(terminal: str) -> str:
    """What *terminal* showed, its escape sequences and trailing blanks gone, up to the line
    the command line ends every run with."""
    text = re.sub(r"\r+\n?", "\n", strip_escape_sequences(terminal))
    text = "\n".join(line.rstrip() for line in text.split("\n"))
    return _OUTPUT_DIRECTORY.sub("", text).strip("\n")


def why_not_refused(seen: LoginSeen) -> "str | None":
    """Why *seen* is not a login refused before any shell opened, or ``None`` where it is: no
    banner, and the child ended by itself with 1, the status of an error; one ended by a
    signal has another. THE ONE READING of that, for the judge of a refusal owed and each
    filed refusal's bound."""
    if banner_shown(seen.terminal):
        return "a shell was opened"
    if seen.escaped:
        return "the login had to be left"
    if seen.code != 1:
        return f"otto ended with status {seen.code}, not the 1 of an error"
    if seen.end_fault is not None:
        return f"the login did not end: {seen.end_fault}"
    return None


class Printer(enum.Enum):
    """What printed the error a captured login ended with."""

    COMMAND_LINE = "the command line"
    PYTHON = "python"
    """A child that called the library and let the error end it."""


def error_heads(error: "type[BaseException]", by: Printer) -> "tuple[str, ...]":
    """THE ONE LIST of how the line of an *error* that ended a login starts, printed *by* one
    of the two: the class, bare or with its own module, which ends a traceback; and, from the
    command line alone, ``error``, bare, which names no class. A Python child shows its error's
    class always. A class of that name in another module is another error."""
    name = error.__name__
    names = (name,) if error.__module__ == "builtins" else (name, f"{error.__module__}.{name}")
    return ("error", *names) if by is Printer.COMMAND_LINE else names


_BOX_TOP = re.compile(r"\u256d.*\bTraceback \(most recent call last\).*\u256e")
_BOX_SIDES = re.compile(r"\u2502.*\u2502")
_BOX_END = re.compile(r"\u2570.*\u256f")
"""The box the command line draws round a crash's frames: its top, a line in it, its end."""

_TRACEBACK = "Traceback (most recent call last):"
"""What starts Python's traceback; its frames are the indented lines after it."""

_FRAME = re.compile(r'  File "(?P<file>[^"]+)", line (?P<line>\d+), in .+')
_MARKS = re.compile(r" +[~^][~^ ]*")
_ELIDED = re.compile(r" +\.\.\.<(?P<lines>\d+) lines>\.\.\.")
"""A frame's first line, the marks Python puts under its source, and what stands for the lines
of a long statement that Python leaves out."""


@dataclasses.dataclass(frozen=True)
class _Tracebacks:
    """What of a terminal's lines is a traceback (:func:`_tracebacks`)."""

    frames: "frozenset[int]"
    """The lines, by number, that are its frames."""

    end: "int | None"
    """The line after the last one's frames, where the error it ends with starts; ``None``
    where there is no traceback."""


def _tracebacks(lines: "list[str]") -> _Tracebacks:
    """THE ONE READING of the tracebacks among *lines*: the closed box the command line draws,
    and what Python indents under its first line, each frame of it read by :func:`_frame_end`.
    A box that is not closed, and a frame outside a traceback, are only text."""
    frames: "set[int]" = set()
    end: "int | None" = None
    at = 0
    while at < len(lines):
        start = at
        at += 1
        if _BOX_TOP.fullmatch(lines[start]):
            while at < len(lines) and _BOX_SIDES.fullmatch(lines[at]):
                at += 1
            if at < len(lines) and _BOX_END.fullmatch(lines[at]):
                at = end = at + 1
                frames.update(range(start, at))
        elif lines[start] == _TRACEBACK:
            while at < len(lines) and (not lines[at] or lines[at].startswith(" ")):
                after = _frame_end(lines, at)
                frames.update(range(at, after))
                at = max(after, at + 1)
            end = at
    return _Tracebacks(frozenset(frames), end)


def _frame_end(lines: "list[str]", at: int) -> int:
    """The line after the frame that starts at *at*, or *at* where none does.

    Under its ``File`` line a frame has the source of its statement, as many lines of it as
    this Python prints, and the marks under them. What is a source line is read off the file
    the frame names, never guessed: a frame of no file, or of one that cannot be read, has
    none, and a line the file does not have there is no part of the frame.
    """
    frame = _FRAME.fullmatch(lines[at])
    if frame is None:
        return at
    named = frame["file"]
    source = [] if named.startswith("<") else linecache.getlines(named)
    number, first = int(frame["line"]) - 1, at + 1
    at = first
    while at < len(lines):
        elided = _ELIDED.fullmatch(lines[at]) if at > first else None
        if elided is not None:
            number += int(elided["lines"])
        elif number < len(source) and _is_source(lines[at], source[number]):
            number += 1
        elif at == first or not _MARKS.fullmatch(lines[at]):
            break
        at += 1
    return at


def _is_source(line: str, source: str) -> bool:
    """Whether *line* of a frame prints the *source* line, whatever the two are indented by."""
    return line.strip() == source.strip() and (not line or line.startswith("    "))


def raised_last(terminal: str, error: "type[BaseException]", by: Printer) -> "str | None":
    """THE ONE READING of the error that ended a login: all *terminal* shows from the line that
    starts it, joined to one line, since otto folds a long message; ``None`` where that is no
    *error*. Whatever was printed after that error is in it, so a judge of the whole message
    refuses it.

    It starts with one of its :func:`error_heads`, and nothing before it, on the first line
    after the last traceback's frames (:func:`_tracebacks`): a later line is of its message.
    With no traceback, it is the last line that starts so."""
    heads = "|".join(map(re.escape, error_heads(error, by)))
    head = re.compile(rf"^(?:{heads}): ", re.MULTILINE)
    text = last_words(terminal)
    lines = text.split("\n")
    end = _tracebacks(lines).end
    if end is None:
        starts = list(head.finditer(text))
        start = starts[-1] if starts else None
    else:
        text = "\n".join(lines[end:]).lstrip("\n")
        start = head.match(text)
    return None if start is None else " ".join(text[start.end() :].split())


def ended_raising(
    seen: LoginSeen, error: "type[BaseException]", message: str, *, by: Printer
) -> bool:
    """Whether *seen* is a login refused before any shell opened that ended with *error*
    (:func:`raised_last`), its message all of *message* (a regex)."""
    said = raised_last(seen.terminal, error, by)
    return (
        why_not_refused(seen) is None
        and said is not None
        and re.fullmatch(message, said) is not None
    )


def outside_the_frames(terminal: str) -> str:
    """What *terminal* showed but for the frames of its tracebacks (:func:`_tracebacks`), whose
    source lines are otto's code. A line printed among them stays, and so does every error of a
    chain, with all it says, not the last one alone."""
    lines = last_words(terminal).split("\n")
    frames = _tracebacks(lines).frames
    return "\n".join(line for at, line in enumerate(lines) if at not in frames)


def other_road(terminal: str) -> "str | None":
    """What *terminal* shows of another road to an account than a login as them; ``None`` where
    nothing is. otto's proxying line is looked for in all of it (:func:`proxying_to`): no
    source line of otto's reads as one. ``su`` and ``sudo``, a folded line read whole, are
    looked for everywhere but in a traceback's frames (:func:`outside_the_frames`), whose
    source names them for reasons of its own (``sudo=sudo``)."""
    shown = outside_the_frames(terminal)
    targets = proxying_to(terminal) or switch_targets(shown)
    if targets:
        return f"a switch to {targets} was started"
    return "another road was tried" if fell_back(" ".join(shown.split())) else None


def refused_undialled(seen: LoginSeen, message: str, *, by: Printer) -> bool:
    """THE ONE READING of a login otto refused before it dialled: it ended with otto's
    ``LoginProxyError``, whose text is all of *message* (a regex), and nothing on the terminal
    says that another road was tried."""
    ended = ended_raising(seen, LoginProxyError, message, by=by)
    return ended and other_road(seen.terminal) is None


DIRECT_LOGIN_SENTENCE = (
    "{host}: login is authenticated as {login!r}, but --user {user!r} resolves to a direct login "
    "of {direct!r}; starting a fresh connection as {direct!r} is not supported."
)
"""otto's refusal, before it dials, of a login naming a user whose chain starts from an account
that is not the connection's (``otto.host.unix_host``)."""


def direct_login_refusal(user: str, *, direct: str, login: str) -> str:
    """The whole of that refusal (:data:`DIRECT_LOGIN_SENTENCE`) as a regex, for *user*, whose
    chain starts from *direct*, on a connection made as *login*."""
    said = DIRECT_LOGIN_SENTENCE.format(host="", login=login, user=user, direct=direct)
    return NAME + re.escape(said)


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


def _never_opened(capture: LoginCapture, resolved: ResolvedCell) -> "LoginSeen | None":
    """Enter the login on *capture* (already started); ``None`` once its shell waits, else
    what was seen of one that never opened, brought to its end."""
    try:
        enter(capture, resolved)
    except AssertionError:
        ending = ended_or_left(capture, resolved)
        terminal = decoded(capture.terminal)
        return LoginSeen(entered=False, code=ending.code, terminal=terminal, escaped=ending.escaped)
    return None


def enter_and_ask(
    capture: LoginCapture, resolved: ResolvedCell, typed: "Mapping[str, str]", *, by_exit: bool
) -> LoginSeen:
    """THE ONE LIFE of a login owed a shell, on *capture* (already started): enter it, type
    each command of *typed* in order, and leave it with ``exit`` (*by_exit*) or otto's
    escape.

    *typed* maps a field of :class:`LoginSeen` to the command whose value it holds. A login
    that never opens is seen ended: the child's status once the terminal closes.
    """
    unopened = _never_opened(capture, resolved)
    if unopened is not None:
        return unopened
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


def enter_and_answer(capture: LoginCapture, resolved: ResolvedCell) -> LoginSeen:
    """The life of a login to a shell with no accounts, on *capture* (already started): enter
    it, have it answer a fresh word through the cell's own vocabulary
    (:func:`~tests.conformance._login_session.replied`), and leave with otto's escape."""
    unopened = _never_opened(capture, resolved)
    if unopened is not None:
        return unopened
    replies: "list[Reply]" = []
    said = passes(lambda: replies.append(replied(capture, resolved, fresh_token())))
    ending = left_anyway(capture, resolved)
    return LoginSeen(
        entered=True,
        code=ending.code,
        terminal=decoded(capture.terminal),
        answered=said,
        echoed=any(reply.echoed for reply in replies),
        leave_fault=ending.fault,
        escaped=ending.escaped,
    )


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


def judge_opened(seen: LoginSeen, label: str, what: str) -> None:
    """The login opened a shell that showed a fresh word as it was typed and answered it, and
    left by otto's escape it ended with status 0: all a host with no accounts can be asked of
    one."""
    shown = shown_text(seen.terminal)
    assert seen.entered, f"{label}: {what} opened no shell; the terminal showed {shown}"
    assert seen.answered, f"{label}: {what}: the shell did not answer a fresh word: {shown}"
    assert seen.echoed, f"{label}: {what}: the shell did not show what was typed: {shown}"
    assert seen.leave_fault is None, f"{label}: {what}: leaving it failed: {seen.leave_fault}"
    assert seen.end_fault is None, f"{label}: {what}: the login did not end: {seen.end_fault}"
    assert seen.code == 0, f"{label}: {what}: left by otto's escape, otto ended {seen.code}"


def judge_refused_login(
    seen: LoginSeen, refusal: ServerRefusal, label: str, what: str, *, by: Printer
) -> None:
    """The login was denied as *refusal* words it, naming the user: before any shell opened
    (:func:`why_not_refused`), with that denial the error it ended with (:func:`raised_last`),
    and with no sign on the terminal of a switch or ``sudo`` (:func:`other_road`)."""
    shown = shown_text(seen.terminal)
    for why in (why_not_refused(seen), other_road(seen.terminal)):
        assert why is None, f"{label}: {what}: {why}: {shown}"
    said = raised_last(seen.terminal, refusal.denies, by)
    denied = said is not None and refusal.worded(said)
    assert denied, f"{label}: {what}: it did not end with {refusal}: {shown}"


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
            except AssertionError as failed:
                gathered.append(str(failed))
        if gathered:
            _LOG.error("gathered before the failure: %s", "\n".join(gathered))
        raise


def wrong_entries(seen: LoginSeen, user: str, label: str) -> "dict[str, Callable[[], None]]":
    """The judge of who a login is (:func:`judge_entered_as`) takes *seen*, *user*'s, here; the
    wrong ones, each wrong in one thing it reads, are returned."""
    judge_entered_as(seen, user, label, "the honest login")
    assert seen.whoami is not None
    failed = dataclasses.replace(seen.whoami, retcode=1)
    timed_out = dataclasses.replace(seen.whoami, timed_out=True)
    wrong = {
        "no shell": dataclasses.replace(seen, entered=False),
        "a shell that was not asked who it is": dataclasses.replace(seen, whoami=None),
        "a who-am-I with a failed status": dataclasses.replace(seen, whoami=failed),
        "a who-am-I that timed out": dataclasses.replace(seen, whoami=timed_out),
        "a login whose leaving failed": dataclasses.replace(seen, leave_fault="stuck"),
        "a login whose capture could not end": dataclasses.replace(seen, end_fault="stuck"),
        "a login left by the escape that ended non-zero": dataclasses.replace(
            seen, left=None, code=1
        ),
    }
    offers: "dict[str, Callable[[], None]]" = {
        f"{name}, offered as {user}'s": lambda made=made: judge_entered_as(made, user, label, "c")
        for name, made in wrong.items()
    }
    offers["another user's who-am-I"] = lambda: judge_entered_as(seen, REFUSED_USER, label, "c")
    return offers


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


def _frames_naming_sudo() -> str:
    """A traceback whose one frame is a source line of this module's that names ``sudo``: one
    that would be another road (:func:`~tests.conformance._options.fell_back`) as mere text."""
    source = linecache.getlines(__file__)
    number, line = next((n, line) for n, line in enumerate(source, 1) if fell_back(line))
    return f'{_TRACEBACK}\r\n  File "{__file__}", line {number}, in login\r\n    {line.strip()}\r\n'


def wrong_refusals(
    opened: LoginSeen, refusal: ServerRefusal, label: str, *, by: Printer
) -> "dict[str, Callable[[], None]]":
    """The judge of a refused login (:func:`judge_refused_login`) on made states: an honest
    denial passes here, however its line starts *by* what printed it (:func:`error_heads`) and
    under a traceback whose source names ``sudo``, and the wrong ones are returned, *opened*
    (a login that landed) among them."""
    user, denied = refusal.account, str(refusal.error("h"))
    frames = _frames_naming_sudo()
    otto = error_heads(LoginProxyError, by)[0]
    during = "\r\nDuring handling of the above exception, another exception occurred:\r\n\r\n"
    for head in error_heads(refusal.denies, by):
        said = f"{head}: {denied}\r\n"
        for terminal in (said, f"{frames}{said}"):
            honest = LoginSeen(entered=False, code=1, terminal=terminal)
            judge_refused_login(honest, refusal, label, f"an honest refusal under {head!r}", by=by)
    honest = dataclasses.replace(honest, terminal=said)

    def showing(terminal: str) -> LoginSeen:
        return dataclasses.replace(honest, terminal=terminal)

    wrong = {
        "an opened shell": opened,
        "a refusal of another account": showing(f"{head}: {naming_another(denied, user)}\r\n"),
        "otto's own refusal, before it dialled": showing(
            f"{otto}: "
            f"{DIRECT_LOGIN_SENTENCE.format(host='h', login='x', user=user, direct=user)}\r\n"
        ),
        "a lost connection naming them": showing(f"ConnectionError: {user}\r\n"),
        "a refusal in another error": showing(f"RuntimeError: {head}: {denied}\r\n"),
        "a refusal, then an error of the cleanup": showing(
            f"{said}\r\nRuntimeError: closing failed\r\n"
        ),
        "a refusal that ended 0": dataclasses.replace(honest, code=0),
        "a refusal ended by a signal": dataclasses.replace(honest, code=-15),
        "a refusal that had to be left": dataclasses.replace(honest, escaped=True),
        "a refusal after a banner": showing(f"{BANNER.decode()} h (ssh).\r\n{said}"),
        "a refusal once a switch was started": showing(f"[otto] proxying to {user}...\r\n{said}"),
        "a refusal once su was typed": showing(f"su - {user}\r\n{said}"),
        "a refusal once su was typed, under a traceback": showing(f"su - {user}\r\n{frames}{said}"),
        "a refusal once sudo was asked": showing(f"sudo: a password is required\r\n{said}"),
        "a refusal under a traceback, naming sudo itself": showing(
            f"{frames}{head}: {denied} (sudo)\r\n"
        ),
        "a refusal in a chain that a switch began": showing(
            f"{frames}LoginProxyError: h: becoming {user!r} asked for a password\r\n"
            f"{during}{frames}{said}"
        ),
        "a refusal in a chain whose folded first error tells of a switch": showing(
            f"{frames}RuntimeError: [otto] proxying to\r\n{user}...\r\n{during}{frames}{said}"
        ),
        "a refusal with a switch started among the frames": showing(
            f"{frames}  [otto] proxying to {user}...\r\n{said}"
        ),
        "a refusal with su typed under a frame of no file": showing(
            f'{_TRACEBACK}\r\n  File "<string>", line 1, in <module>\r\n    su - {user}\r\n{said}'
        ),
        "a refusal with a frame that is in no traceback": showing(
            f"{frames.removeprefix(_TRACEBACK)}{said}"
        ),
        "a refusal in a box that is not closed": showing(
            f"\u256d\u2500 {_TRACEBACK.rstrip(':')} \u2500\u256e\r\n"
            f"\u2502 su - {user} \u2502\r\n{said}"
        ),
        "a refusal on a later line of another error's message": showing(
            f"{frames}RuntimeError: wrapper failed\r\n{said}"
        ),
        "a refusal by a class of that name in another module": showing(
            f"other.{refusal.denies.__name__}: {denied}\r\n"
        ),
        "a refusal in another module's error": showing(f"re.error: {denied}\r\n"),
        "a password asked by su": showing(f"{otto}: h: becoming {user!r} asked for a password\r\n"),
        "a refusal whose capture could not end": dataclasses.replace(
            honest, end_fault="the child had not ended after 10.0s"
        ),
    }
    if by is Printer.PYTHON:
        wrong["a refusal as the command line heads it"] = showing(f"error: {denied}\r\n")
    return {
        f"{name}, offered as the refusal of {user}": lambda seen=seen: judge_refused_login(
            seen, refusal, label, "c", by=by
        )
        for name, seen in wrong.items()
    }
