"""What a ``login`` puts in front of a person: none of otto's frame.

The login half of the frame contract (``test_frame_contract.py`` is the
output half). A ``login`` hands the person's terminal to the remote shell, and
otto writes what that shell sends to two places a person reads: the terminal
itself and the run's ``session.log``. Neither is a sink of this process, so
the login runs in a child on a pseudo-terminal
(``tests/conformance/_login_capture.py``), whose marker ids are written to a
file this process reads back, and the child's terminal bytes and
``session.log`` are judged by the item's frame verdict when the capture ends,
whatever the body did. The body asserts no findings itself.

A plain login mints no marker: otto frames nothing of its own there. A login
as a user reached through a login proxy does, to type the proxy's hop, and
that is the login a leak was once seen in. So each cell with a proxied leg
(``@pytest.mark.legs("proxied")``) also logs in as the first user its lab
entry declares reachable only through a proxy, and that login must have
minted: one that minted nothing means the recorder was not installed in the
child, and the frame check would have been blind.

Two ways in, one per family:

* a unix host, through the command line: ``otto -l <lab> host --term <term>
  <host id> login``, with ``--user <proxy user>`` on the proxied leg; the lab
  and host id are those of the bed's lab data, read through the project the
  bed's own end-to-end tests use;
* a container, one layer down, through ``BaseHost.login`` in the child
  (``tests/conformance/_login_child.py``'s container form): a container
  reaches the command line only through a project's compose file, and the
  bed's container cells have none. The child opens the parent and the
  container as the container cells do, writes the run to an output directory
  of the capture's, and awaits ``login()``.

Each item waits for the banner and then for the shell to draw a prompt
(:data:`PROMPT_DRAWN`: the prompt-ending characters otto's console reset
reads a prompt by, at the end of what was read; the rest of the prompt is the
shell's own choice) and for the terminal to stay quiet after it, types a
command whose answer differs from its echo, waits for the answer, types a
lookalike of an END marker built from an id otto never minted, which must not
be a finding, and leaves: with otto's escape on the command line, which
prints otto's ``disconnected`` line, or with ``exit`` in a container. The
answered command is what shows the login worked; the child must then end
with status 0. The control proves the instrument reads ``session.log``: its
planted marker, typed split so the echo cannot hold it, must be an output line
there and on the terminal. Whether ``session.log`` is complete is not this
contract's subject; only that none of otto's frame reaches it. A container whose
runtime refuses the login's shell draws no prompt, and the item fails saying
the runtime refused it.

Each item notes which login it made (``note_observable``): a direct one, or
one through a login proxy on the proxied leg; a container's note adds that its
terminal also carries the log lines of opening its parent host.

Bed venue only (``tests/conformance/_venue.py``, ``BED_ONLY_MODULES``): a
hermetic cell is in no lab the command line can name.
"""

import re
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from otto.host.command_frame import SessionMarkers
from otto.host.options import UNESCAPED_IAC
from otto.utils import wait_for
from tests.conformance import _login_child
from tests.conformance._bed import bed_exact_output, bed_host_id, bed_lab_of
from tests.conformance._container_cells import ensure_running
from tests.conformance._entry import CONTAINER, PROXIED, UNIX
from tests.conformance._frame_stimuli import NEVER_MINTED_ID
from tests.conformance._framing import declare_injection
from tests.conformance._login_capture import (
    LOGIN_END_SECONDS,
    LOGIN_PLACES,
    LoginCapture,
    login_run_dir,
    session_log_output,
)
from tests.conformance._options import fresh_token
from tests.conformance._resolved import ResolvedCell
from tests.conformance._sample import cell_label
from tests.conformance._vocabulary import OTTO_SENTINEL_PREFIX
from tests.e2e._otto_subprocess import PROJECT1
from tests.e2e.host._pty_driver import BANNER, DISCONNECTED, round_trip

# The item timeout covers the worst failing item: the banner and prompt share
# one 60 s deadline (_OPEN_S), two answers take up to 30 s each (_ANSWER_S),
# leaving waits up to 30 s for the disconnected line and 30 s for the child to
# end (_END_S), and when that last wait fails the capture's own leave runs:
# 30 s after the escape and 30 s after SIGTERM (_login_capture.LOGIN_END_SECONDS,
# _TERM_SECONDS). That is 240 s, and the rest of 300 s is for a container cell's
# first start and the kill. Under pyproject's 180 s default a timeout could fire
# inside the capture's leave, cutting the SIGTERM that logs a console out.
pytestmark = [pytest.mark.asyncio, pytest.mark.conformance, pytest.mark.timeout(300)]

#: This module also draws the bed's container cells (``tests/conformance/conftest.py``).
CONTAINER_CELLS = True

LOGIN_TERMS = ("ssh", "telnet", "console")
"""The terms a person logs in to a unix host by."""

BANNER_LINE = re.compile(re.escape(BANNER) + rb"[^\n]*\n")
"""The whole line :data:`BANNER` starts."""

# The prompt class is the one otto.host.console._INTERRUPT_LANDED reads a
# redrawn prompt by (``[$#>%] ?``); here it must end what was read, allowing
# only terminal escape sequences after it (BusyBox's ash asks for the cursor
# position, ``ESC [ 6 n``, right after its prompt).
PROMPT_DRAWN = re.compile(
    rb"[$#>%] ?(?:\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\))*\Z"
)
"""A prompt at the end of what the terminal has shown: the shell waits for the person."""

RUNTIME_REFUSED = b"OCI runtime exec failed"
"""What the container runtime prints when it refuses to start the login's shell."""

LOOKALIKE = f"{OTTO_SENTINEL_PREFIX}{NEVER_MINTED_ID}_END"
"""An END marker's shape, from an id no session mints: printed, it must not be a finding."""

#: What every login item watches; the note of the login it made follows it.
WATCHED = (
    "what a login writes to the person's terminal and to its session.log: a typed command's "
    "answer, and none of otto's frame, a lookalike of an END marker included"
)

#: The note of a direct login: the one every unix host and container makes.
DIRECT = f"{WATCHED}; logged in directly"

#: The note of a login as a user reached through a login proxy, on the proxied leg.
THROUGH_A_PROXY = f"{WATCHED}; logged in through a login proxy, which minted the proxy's markers"

#: What a container's note adds: the terminal holds more than the shell's bytes.
CONTAINER_TERMINAL = (
    "; a container's terminal also carries the log lines of opening its parent host, which "
    "are judged with the rest"
)

#: How long the banner and the prompt together may take: a hopped guest's login
#: dials through its hop.
_OPEN_S = 60.0

#: How long the terminal must stay quiet after a prompt before the person types:
#: a prompt character can end a read in the middle of a message of the day.
_QUIET_S = 0.5

#: How long a typed command's answer may take to come back.
_ANSWER_S = 30.0

#: How long the login may take to end once the person has left.
_END_S = LOGIN_END_SECONDS

#: How much of the terminal a failure message quotes.
_SHOWN_BYTES = 2000


def applicable_cell(resolved: ResolvedCell) -> bool:
    """A container, or a unix host over a term a person logs in by (:data:`LOGIN_TERMS`).

    ``UNIX`` with a term in ``LOGIN_TERMS``, or ``CONTAINER``; an embedded
    board's console is not a shell a person is handed here. A proxied leg is
    in only where its lab entry declares a user reached through a proxy: the
    leg's own proxied session is built by the suite from a copy of the entry
    (``tests/conformance/_entry.py``, :func:`proxied_entry`), which the
    command line never reads, so the proxied login the command line can make
    is ``--user`` as such a user, and an entry that declares none has no
    proxied login to make.

    A console whose server does not parse telnet (it declares
    :data:`~otto.host.options.UNESCAPED_IAC`) is out: the bridge's window-size
    frame reaches its guest as typed bytes and the byte after it is lost, so
    the login loses the person's first keystroke and a failed item leaves the
    console logged in.
    """
    if resolved.leg == PROXIED and not resolved.proxy_users:
        return False
    if resolved.cell.term == "console" and bed_exact_output(resolved.cell) is UNESCAPED_IAC:
        return False
    return resolved.family == CONTAINER or (
        resolved.family == UNIX and resolved.cell.term in LOGIN_TERMS
    )


def shown(capture: LoginCapture) -> str:
    """The end of what the terminal showed, for a failure message."""
    return f"the terminal showed, at its end:\n{capture.terminal[-_SHOWN_BYTES:]!r}"


def proxy_user(resolved: ResolvedCell) -> str:
    """The user the proxied leg logs in as: the first its lab entry reaches only through a proxy."""
    assert resolved.proxy_users, (
        f"{cell_label(resolved)}: the proxied leg's lab entry declares no user reached "
        f"through a proxy, so the command line has no proxied login to make"
    )
    return resolved.proxy_users[0].login


def cli_argv(resolved: ResolvedCell) -> "list[str]":
    """otto's argv for a login to *resolved*'s unix host, as its lab data names it."""
    element = resolved.cell.element
    argv = ["-l", bed_lab_of(element), "host", "--term", resolved.cell.term]
    argv += [bed_host_id(element), "login"]
    if resolved.leg == PROXIED:
        argv += ["--user", proxy_user(resolved)]
    return argv


async def login_capture(resolved: ResolvedCell, directory: Path, *, plant: bool) -> LoginCapture:
    """The capture of a login to *resolved*'s host, not yet started.

    A container's is the child's container form, on this worker's running
    container of the cell (started here if none is, so the child starts none).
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
    return LoginCapture(cli_argv(resolved), directory=directory, roots=PROJECT1, plant=plant)


def login_observable(resolved: ResolvedCell) -> str:
    """What *resolved*'s login item watches: which login it made, and a container's extra lines."""
    observable = THROUGH_A_PROXY if resolved.leg == PROXIED else DIRECT
    if resolved.family == CONTAINER:
        observable += CONTAINER_TERMINAL
    return observable


def _prompt_settled(capture: LoginCapture, deadline: float) -> None:
    """Wait for a prompt at the end of what was shown, then for the terminal to stay quiet.

    A prompt character can end a read in the middle of text the host prints
    before its prompt (a message of the day ending a read on ``%``, ``#``,
    ``$`` or ``>``). So after a prompt the terminal must show nothing more for
    :data:`_QUIET_S`; when it does, either everything shown so far still ends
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
        capture.drain(min(_QUIET_S, left()))
        return PROMPT_DRAWN.search(capture.terminal) is not None

    def quiet() -> bool:
        fresh = capture.drain(_QUIET_S)
        if fresh and not PROMPT_DRAWN.search(capture.terminal):
            wait_for(
                prompt_shown,
                left(),
                interval=0,
                on_timeout="no prompt ended what the terminal showed",
            )
        return not fresh

    capture.expect(PROMPT_DRAWN, timeout=left())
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
    Banner and prompt share one deadline of :data:`_OPEN_S`.

    A container whose runtime refused to start the login's shell draws no
    prompt; the failure then says the runtime refused it.
    """
    deadline = time.monotonic() + _OPEN_S
    try:
        capture.expect(BANNER_LINE, timeout=_OPEN_S)
        _prompt_settled(capture, deadline)
    except TimeoutError as error:
        if resolved.family == CONTAINER and RUNTIME_REFUSED in capture.terminal:
            raise AssertionError(
                f"{cell_label(resolved)}: the container runtime refused the login's shell; "
                f"{shown(capture)}"
            ) from error
        raise AssertionError(
            f"{cell_label(resolved)}: no {BANNER!r} line followed by a prompt the terminal "
            f"stayed quiet after, within {_OPEN_S}s; {shown(capture)}"
        ) from error


def answered(
    capture: LoginCapture, resolved: ResolvedCell, token: str, *, typed: "str | None" = None
) -> str:
    """Have the shell print *token* through the cell's plant, wait for it as a line; the line.

    *typed*, when given, is the shell word typed in *token*'s place: one the
    shell turns into *token* (:func:`split_word`), so the typed command's echo
    does not hold *token* itself.
    """
    command = resolved.vocabulary.distinct_answer_template.format(token=typed or token)
    answer = resolved.vocabulary.distinct_answer_value_template.format(token=token)
    try:
        round_trip(capture, command, answer, timeout=_ANSWER_S)
    except TimeoutError as error:
        raise AssertionError(
            f"{cell_label(resolved)}: {command!r} was not answered {answer!r} within "
            f"{_ANSWER_S}s; {shown(capture)}"
        ) from error
    return answer


def split_word(token: str) -> str:
    """*token* as a POSIX shell word whose typed text does not hold its marker prefix whole.

    An empty quoted string after :data:`OTTO_SENTINEL_PREFIX` (``__OTTO_''<id>_END``):
    the shell joins the parts back into *token*, so only the command's output
    holds the whole marker, never the echo of what was typed. Every login cell's
    shell is POSIX (:func:`applicable_cell`).
    """
    if not token.startswith(OTTO_SENTINEL_PREFIX):
        raise ValueError(f"{token!r} does not start with {OTTO_SENTINEL_PREFIX!r}")
    return f"{OTTO_SENTINEL_PREFIX}''{token[len(OTTO_SENTINEL_PREFIX) :]}"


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
            capture.expect(DISCONNECTED, timeout=_END_S)
        except TimeoutError as error:
            raise AssertionError(
                f"{cell_label(resolved)}: no {DISCONNECTED!r} within {_END_S}s; {shown(capture)}"
            ) from error
    try:
        return capture.finish(_END_S)
    except TimeoutError as error:
        raise AssertionError(
            f"{cell_label(resolved)}: the login had not ended {_END_S}s after the person "
            f"left; {shown(capture)}"
        ) from error


@pytest.mark.entries("login")
@pytest.mark.legs("proxied")
@pytest.mark.observable(
    "a login's terminal and its session.log, searched for otto's frame markers and for a "
    "lookalike of an END marker"
)
async def test_a_login_shows_no_frame(
    resolved_cell: ResolvedCell, tmp_path: Path, note_observable: "Callable[[str], None]"
) -> None:
    """A login shows the shell's answer, and none of otto's frame on the terminal or in the log.

    On a container this is ``BaseHost.login``, not the command line. The note
    is made first, so an item that fails still says which login it made.
    """
    note_observable(login_observable(resolved_cell))
    label = cell_label(resolved_cell)
    token = fresh_token()
    capture = await login_capture(resolved_cell, tmp_path / "login", plant=False)
    with capture:
        enter(capture, resolved_cell)
        # The answered command is the proof the login worked: a container's
        # child exits 0 whenever ``login()`` raised nothing (_login_child).
        answered(capture, resolved_cell, token)
        answered(capture, resolved_cell, LOOKALIKE)
        code = leave(capture, resolved_cell)
    assert code == 0, f"{label}: the login ended with status {code}; {shown(capture)}"
    if resolved_cell.leg == PROXIED:
        assert capture.mints(), (
            f"{label}: a login through a proxy minted no marker, so the recorder was not "
            f"installed in the child and the frame check was blind; {shown(capture)}"
        )


# ==========================================================================
# POSITIVE CONTROL -- proof that this observable CAN GO RED on this cell
# ==========================================================================


@pytest.mark.entries("login")
@pytest.mark.legs("proxied")
@pytest.mark.positive_control("login-frame")
@pytest.mark.frame_leak_expected(
    "the control has the login's shell print an END marker of an id the child minted before "
    "the login, to prove the capture finds it on the terminal and in session.log"
)
async def test_a_planted_marker_is_found_on_the_terminal_and_in_the_session_log(
    resolved_cell: ResolvedCell, tmp_path: Path
) -> None:
    """The contract's control: a marker the child minted, printed by the shell, is found twice.

    The child mints one marker through the product's own mint before the
    login starts (``plant=True``); the item declares it as its injection in
    both of a login's places, and the shell prints it as the END marker's
    shape. The item passes only by its frame verdict finding exactly that
    marker on the terminal and in ``session.log``.

    The marker is typed split (:func:`split_word`), so the echo of the typed
    command never holds it and the frame check, which reads for a marker
    anywhere, can only find it in what the shell printed.
    """
    label = cell_label(resolved_cell)
    capture = await login_capture(resolved_cell, tmp_path / "login", plant=True)
    with capture:
        enter(capture, resolved_cell)
        # The child records the plant before the login starts, so once the
        # shell has answered it is in the file.
        answered(capture, resolved_cell, fresh_token())
        markers = SessionMarkers.for_session(session_id=capture.planted)
        declare_injection(markers, places=LOGIN_PLACES)
        marker = f"{markers.prefix}END"
        answer = answered(capture, resolved_cell, marker, typed=split_word(marker))
        code = leave(capture, resolved_cell)
    assert code == 0, f"{label}: the login ended with status {code}; {shown(capture)}"
    assert_printed(capture, resolved_cell, answer)
