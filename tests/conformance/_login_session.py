"""How a person's ``login`` is driven: which command line makes it, and how it is entered,
answered and left.

Shared by the contracts that make a ``login`` on a pseudo-terminal
(``test_frame_login_contract.py``, ``test_identity_login_contract.py`` and
``test_identity_login_library_contract.py``), so the command line, the wait for a
prompt and the way out are decided once. The capture itself, and its frame
judgement, are ``tests/conformance/_login_capture.py``.

A person types once the shell has drawn its prompt and the terminal has gone
quiet (:func:`enter`), reads a typed command's answer as a line of its own
(:func:`answered`, :func:`typed_value`), and leaves with otto's escape or, in a
container, ``exit`` (:func:`leave`).
"""

import re
import time
from dataclasses import dataclass
from pathlib import Path

from otto.host.options import UNESCAPED_IAC
from otto.result import CommandResult
from otto.utils import ESCAPE_SEQUENCE, Status, strip_escape_sequences, wait_for
from tests.conformance import _login_child
from tests.conformance._bed import bed_exact_output, bed_host_id, bed_lab_of
from tests.conformance._container_cells import ensure_running
from tests.conformance._entry import CONTAINER, PROXIED, UNIX, command_line_user, on_console
from tests.conformance._framing import plain_text
from tests.conformance._login_capture import (
    LOGIN_END_SECONDS,
    LoginCapture,
    login_run_dir,
    session_log_output,
)
from tests.conformance._options import fresh_token
from tests.conformance._resolved import ResolvedCell
from tests.conformance._sample import cell_label
from tests.conformance._vocabulary import OTTO_SENTINEL_PREFIX
from tests.e2e._otto_subprocess import PROJECT1
from tests.e2e.host._pty_driver import BANNER, DISCONNECTED, output_line, round_trip

LOGIN_TERMS = ("ssh", "telnet", "console")
"""The terms a person logs in to a unix host by."""

BANNER_LINE = re.compile(re.escape(BANNER) + rb"[^\n]*\n")
"""The whole line :data:`BANNER` starts."""


# The prompt class is the one otto.host.console._INTERRUPT_LANDED reads a
# redrawn prompt by (``[$#>%] ?``); here it must end what was read, allowing
# only terminal escape sequences after it (BusyBox's ash asks for the cursor
# position, ``ESC [ 6 n``, right after its prompt).
def at_the_end(prompt: bytes) -> "re.Pattern[bytes]":
    """*prompt* (a pattern) ending what was read: an optional space, then only terminal
    escape sequences after it."""
    return re.compile(prompt + rb" ?(?:" + ESCAPE_SEQUENCE.encode("ascii") + rb")*\Z")


PROMPT_DRAWN = at_the_end(rb"[$#>%]")
"""A prompt at the end of what the terminal has shown: the shell waits for the person."""

RUNTIME_REFUSED = b"OCI runtime exec failed"
"""What the container runtime prints when it refuses to start the login's shell."""

#: How long the banner and the prompt together may take: a hopped guest's login
#: dials through its hop.
OPEN_S = 60.0

#: How long the terminal must stay quiet after a prompt before the person types:
#: a prompt character can end a read in the middle of a message of the day.
QUIET_S = 0.5

#: How long a typed command's answer may take to come back.
ANSWER_S = 30.0

#: How long the login may take to end once the person has left.
END_S = LOGIN_END_SECONDS

#: How much of the terminal a failure message quotes.
SHOWN_BYTES = 2000


def decoded(raw: bytes) -> str:
    """Terminal bytes as text: THE ONE DECODE of what a login showed."""
    return raw.decode("utf-8", errors="replace")


def shown_text(text: str) -> str:
    """The end of *text* a failure message quotes (:data:`SHOWN_BYTES` of it)."""
    return repr(text[-SHOWN_BYTES:])


def cli_login_cell(resolved: ResolvedCell) -> bool:
    """A unix host over a term a person logs in by (:data:`LOGIN_TERMS`), whose console, if
    that is the term, parses telnet.

    A console whose server does not parse telnet (it declares
    :data:`~otto.host.options.UNESCAPED_IAC`) is out: the bridge's window-size
    frame reaches its guest as typed bytes and the byte after it is lost, so
    the login loses the person's first keystroke and a failed item leaves the
    console logged in.
    """
    if on_console(resolved) and bed_exact_output(resolved.cell) is UNESCAPED_IAC:
        return False
    return resolved.family == UNIX and resolved.cell.term in LOGIN_TERMS


def shown(capture: LoginCapture) -> str:
    """The end of what the terminal showed, for a failure message."""
    return f"the terminal showed, at its end:\n{capture.terminal[-SHOWN_BYTES:]!r}"


def proxy_user(resolved: ResolvedCell) -> str:
    """The user the proxied leg's command line logs in as (:func:`command_line_user`)."""
    user = command_line_user(resolved)
    assert user is not None, (
        f"{cell_label(resolved)}: the proxied leg's lab entry declares no user reached "
        f"through a proxy, so the command line has no proxied login to make"
    )
    return user


def cli_argv(resolved: ResolvedCell, user: "str | None" = None) -> "list[str]":
    """otto's argv for a login to *resolved*'s unix or embedded host, as its lab data names it.

    ``--user`` *user* where given; on the proxied leg, where none is given, the
    leg's own proxied login (:func:`proxy_user`).
    """
    element = resolved.cell.element
    argv = ["-l", bed_lab_of(element), "host", "--term", resolved.cell.term]
    argv += [bed_host_id(element), "login"]
    if user is None and resolved.leg == PROXIED:
        user = proxy_user(resolved)
    if user is not None:
        argv += ["--user", user]
    return argv


async def login_capture(
    resolved: ResolvedCell, directory: Path, *, plant: bool, user: "str | None" = None
) -> LoginCapture:
    """The capture of a login to *resolved*'s host, not yet started.

    A container's is the child's container form, on this worker's running
    container of the cell (started here if none is, so the child starts none).
    Any other host's is the command line (:func:`cli_argv`), as *user* where given.
    """
    if resolved.family == CONTAINER:
        parent, name = await ensure_running(resolved.cell.element)
        return LoginCapture(
            [parent, name, str(login_run_dir(directory))],
            directory=directory,
            roots=PROJECT1,
            plant=plant,
            form=_login_child.CONTAINER,
        )
    return LoginCapture(cli_argv(resolved, user), directory=directory, roots=PROJECT1, plant=plant)


def library_capture(
    resolved: ResolvedCell,
    directory: Path,
    *,
    as_user: "str | None" = None,
    user: "str | None" = None,
) -> LoginCapture:
    """The capture of ``host.login()`` on *resolved*'s own host, a base cell's or a leg's,
    naming *user* where given and inside ``as_user()`` where *as_user* is; not yet started.

    The child's library form: the command line has no word for a leg nor for ``as_user()``.
    """
    run_dir = login_run_dir(directory)
    argv = _login_child.library_argv(resolved, run_dir, as_user=as_user, user=user)
    return LoginCapture(argv, directory=directory, roots=PROJECT1, form=_login_child.LIBRARY)


def prompt_settled(
    capture: LoginCapture, deadline: float, prompt: "re.Pattern[bytes]" = PROMPT_DRAWN
) -> None:
    """Wait for *prompt* at the end of what was shown, then for the terminal to stay quiet.

    THE ONE QUIET-WAIT after a prompt: a shell's (:data:`PROMPT_DRAWN`, the
    default) or any other ending what was read (:func:`at_the_end`).

    A prompt character can end a read in the middle of text the host prints
    before its prompt (a message of the day ending a read on ``%``, ``#``,
    ``$`` or ``>``). So after a prompt the terminal must show nothing more for
    :data:`QUIET_S`; when it does, either everything shown so far still ends
    in a prompt, and the quiet is waited for again, or the prompt is waited
    for again. The prompt is judged on everything shown, not the new bytes
    alone: a read can end between a prompt and the escape sequence after it
    (BusyBox's ``~ # `` then ``ESC [ 6 n``), and the escape alone holds no
    prompt character. For that reason the prompt is waited for again by
    draining and searching everything shown, not by :meth:`LoginCapture.expect`,
    which searches only bytes no read has taken yet. All of it by *deadline*;
    :class:`TimeoutError` past it.
    """

    def left() -> float:
        return max(0.0, deadline - time.monotonic())

    def prompt_shown() -> bool:
        capture.drain(min(QUIET_S, left()))
        return prompt.search(capture.terminal) is not None

    def quiet() -> bool:
        fresh = capture.drain(QUIET_S)
        if fresh and not prompt.search(capture.terminal):
            wait_for(
                prompt_shown,
                left(),
                interval=0,
                on_timeout="no prompt ended what the terminal showed",
            )
        return not fresh

    capture.expect(prompt, timeout=left())
    wait_for(
        quiet,
        left(),
        interval=0,
        on_timeout="the terminal did not stay quiet after a prompt",
    )


def enter(capture: LoginCapture, resolved: ResolvedCell) -> None:
    """Wait as a person does before typing: for the bridge's banner, then the shell's prompt.

    The bridge puts the terminal in raw mode before its banner and discards
    what was typed ahead of that, and a shell still starting (a console's
    ``login(1)`` handing over to it) can lose or mangle what reaches it
    before it reads; a person types once the shell has drawn its prompt
    (:data:`PROMPT_DRAWN`) and the terminal has gone quiet, and so does this.
    Banner and prompt share one deadline of :data:`OPEN_S`.

    A container whose runtime refused to start the login's shell draws no
    prompt; the failure then says the runtime refused it.
    """
    deadline = time.monotonic() + OPEN_S
    try:
        capture.expect(BANNER_LINE, timeout=OPEN_S)
        prompt_settled(capture, deadline)
    except TimeoutError as error:
        if resolved.family == CONTAINER and RUNTIME_REFUSED in capture.terminal:
            raise AssertionError(
                f"{cell_label(resolved)}: the container runtime refused the login's shell; "
                f"{shown(capture)}"
            ) from error
        raise AssertionError(
            f"{cell_label(resolved)}: no {BANNER!r} line followed by a prompt the terminal "
            f"stayed quiet after, within {OPEN_S}s; {shown(capture)}"
        ) from error


@dataclass(frozen=True)
class Reply:
    """What the terminal showed for one typed command, from its first key to its answer."""

    command: str
    """What was typed."""

    line: str
    """The answer, which was shown as a line of its own."""

    read: bytes
    """Everything shown, the answer's line included."""

    @property
    def echoed(self) -> bool:
        """Whether what was typed was shown before the answer.

        Read apart from the answer, which can hold the typed words itself: a
        Zephyr shell answers a word it does not know by printing it back.
        """
        answer = output_line(self.line).search(self.read)
        before = self.read if answer is None else self.read[: answer.start()]
        return self.command in strip_escape_sequences(decoded(before))


def replied(
    capture: LoginCapture, resolved: ResolvedCell, token: str, *, typed: "str | None" = None
) -> Reply:
    """Have the shell print *token* through the cell's plant, wait for it as a line; the reply.

    *typed*, when given, is the shell word typed in *token*'s place: one the
    shell turns into *token* (:func:`split_word`), so the typed command's echo
    does not hold *token* itself.
    """
    command = resolved.vocabulary.distinct_answer_template.format(token=typed or token)
    answer = resolved.vocabulary.distinct_answer_value_template.format(token=token)
    try:
        read = round_trip(capture, command, answer, timeout=ANSWER_S)
    except TimeoutError as error:
        raise AssertionError(
            f"{cell_label(resolved)}: {command!r} was not answered {answer!r} within "
            f"{ANSWER_S}s; {shown(capture)}"
        ) from error
    return Reply(command, answer, read)


def answered(
    capture: LoginCapture, resolved: ResolvedCell, token: str, *, typed: "str | None" = None
) -> str:
    """The line :func:`replied` waits for, for a caller that asks nothing else of the reply."""
    return replied(capture, resolved, token, typed=typed).line


def split_word(token: str) -> str:
    """*token* as a shell word whose typed text does not hold its marker prefix whole.

    An empty quoted string after :data:`OTTO_SENTINEL_PREFIX` (``__OTTO_''<id>_END``):
    the shell joins the parts back into *token*, so only the command's output
    holds the whole marker, never the echo of what was typed. A POSIX shell
    does, and so does a Zephyr shell, which removes the quotes from each word
    before it looks the command up (``subsys/shell/shell_utils.c``, ``make_argv``).
    """
    if not token.startswith(OTTO_SENTINEL_PREFIX):
        raise ValueError(f"{token!r} does not start with {OTTO_SENTINEL_PREFIX!r}")
    return f"{OTTO_SENTINEL_PREFIX}''{token[len(OTTO_SENTINEL_PREFIX) :]}"


#: The word a typed value's first line starts with, and its last line's: each is
#: followed by the value's own token, typed split so the echo never holds it.
_BEGIN, _END = "B", "E"


def typed_value_line(command: str, token: str) -> str:
    """What :func:`typed_value` types for *command*: its output and status between two lines
    only the shell's output holds whole.

    ``B<token>`` before the output and ``E<token>:<status>`` after it, each
    typed with an empty quoted string after its first letter, so the echo of
    the typed line never holds either. The command's error output is its
    output, as a person reads both on one terminal.
    """
    return f"echo {_BEGIN}''{token}; {command} 2>&1; echo {_END}''{token}:$?"


def typed_value_pattern(token: str) -> "re.Pattern[bytes]":
    """The terminal text :func:`typed_value_line` makes the shell print for *token*."""
    begin, end = re.escape(f"{_BEGIN}{token}".encode()), re.escape(f"{_END}{token}:".encode())
    return re.compile(
        rb"[\r\n]" + begin + rb"\r?\n(?P<body>.*?)(?:^|[\r\n])" + end + rb"(?P<status>\d+)\r?\n",
        re.DOTALL | re.MULTILINE,
    )


def value_of(read: bytes, command: str, token: str) -> CommandResult:
    """*command*'s value as the terminal *read* shows it, between its two lines; a timed-out
    value holding what was read where the lines are not both there.

    The body is read as a person sees it (ANSI removed, carriage returns
    dropped), and its last line break is the one before the closing line.
    """
    match = typed_value_pattern(token).search(read)
    if match is None:
        text = plain_text(decoded(read).replace("\r", ""))
        return CommandResult(
            status=Status.Error, output=text, command=command, retcode=-1, timed_out=True
        )
    body = plain_text(decoded(match.group("body")).replace("\r", ""))
    status = int(match.group("status"))
    return CommandResult(
        status=Status.Success if status == 0 else Status.Failed,
        output=body.rstrip("\n"),
        command=command,
        retcode=status,
    )


def typed_value(capture: LoginCapture, command: str) -> CommandResult:
    """Type *command* at the login's prompt; its value, read off the terminal.

    Timed out, holding what the terminal showed, where its closing line does
    not arrive within :data:`ANSWER_S` (:func:`value_of`).
    """
    token = fresh_token()
    capture.sendline(typed_value_line(command, token))
    try:
        read = capture.expect(typed_value_pattern(token), timeout=ANSWER_S)
    except TimeoutError:
        read = capture.terminal[-SHOWN_BYTES:]
    return value_of(read, command, token)


def assert_printed(capture: LoginCapture, resolved: ResolvedCell, answer: str) -> None:
    """*answer* is a line the shell printed in ``session.log``, not only inside an echo."""
    printed = session_log_output(capture.session_log())
    assert answer in printed, (
        f"{cell_label(resolved)}: no output line of session.log is {answer!r}; its output "
        f"lines: {printed!r}; {shown(capture)}"
    )


def leave(capture: LoginCapture, resolved: ResolvedCell) -> int:
    """Leave the login as a person does, and the child's exit status once it has ended."""
    if resolved.family == CONTAINER:
        capture.sendline("exit")
    else:
        capture.disconnect()
        try:
            capture.expect(DISCONNECTED, timeout=END_S)
        except TimeoutError as error:
            raise AssertionError(
                f"{cell_label(resolved)}: no {DISCONNECTED!r} within {END_S}s; {shown(capture)}"
            ) from error
    try:
        return capture.finish(END_S)
    except TimeoutError as error:
        raise AssertionError(
            f"{cell_label(resolved)}: the login had not ended {END_S}s after the person "
            f"left; {shown(capture)}"
        ) from error
