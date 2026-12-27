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

Two ways in, by family:

* a unix host, through the command line: ``otto -l <lab> host --term <term>
  <host id> login``, with ``--user <proxy user>`` on the proxied leg; the lab
  and host id are those of the bed's lab data, read through the project the
  bed's own end-to-end tests use;
* an embedded board, the same way: its one shell, with no user to log in as;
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
with status 0. On an embedded board the typed command must also be shown as it
is typed, which such a shell does only because the login turns it on. The
control proves the instrument reads ``session.log``: its planted marker, typed
split so the echo cannot hold it, must be an output line there and on the
terminal. Whether ``session.log`` is complete is not this
contract's subject; only that none of otto's frame reaches it. A container whose
runtime refuses the login's shell draws no prompt, and the item fails saying
the runtime refused it.

Each item notes which login it made (``note_observable``): a direct one, or
one through a login proxy on the proxied leg; a container's note adds that its
terminal also carries the log lines of opening its parent host.

Bed venue only (``tests/conformance/_venue.py``, ``BED_ONLY_MODULES``): a
hermetic cell is in no lab the command line can name.
"""

from collections.abc import Callable
from pathlib import Path

import pytest

from otto.host.command_frame import SessionMarkers
from tests.conformance._entry import CONTAINER, EMBEDDED, PROXIED
from tests.conformance._frame_stimuli import NEVER_MINTED_ID
from tests.conformance._framing import declare_injection
from tests.conformance._login_capture import LOGIN_PLACES
from tests.conformance._login_session import (
    answered,
    assert_printed,
    cli_login_cell,
    enter,
    leave,
    login_capture,
    replied,
    shown,
    split_word,
)
from tests.conformance._options import fresh_token
from tests.conformance._resolved import ResolvedCell
from tests.conformance._sample import cell_label
from tests.conformance._vocabulary import OTTO_SENTINEL_PREFIX

# The item timeout covers the worst failing item: the banner and prompt share
# one 60 s deadline (_login_session.OPEN_S), two answers take up to 30 s each (ANSWER_S),
# leaving waits up to 30 s for the disconnected line and 30 s for the child to
# end (END_S), and when that last wait fails the capture's own leave runs:
# 30 s after the escape and 30 s after SIGTERM (_login_capture.LOGIN_END_SECONDS,
# _TERM_SECONDS). That is 240 s, and the rest of 300 s is for a container cell's
# first start and the kill. Under pyproject's 180 s default a timeout could fire
# inside the capture's leave, cutting the SIGTERM that logs a console out.
pytestmark = [pytest.mark.asyncio, pytest.mark.conformance, pytest.mark.timeout(300)]

#: This module also draws the bed's container cells (``tests/conformance/conftest.py``).
CONTAINER_CELLS = True

LOOKALIKE = f"{OTTO_SENTINEL_PREFIX}{NEVER_MINTED_ID}_END"
"""An END marker's shape, from an id no session mints: printed, it must not be a finding."""

#: What every login item watches; the note of the login it made follows it.
WATCHED = (
    "what a login writes to the person's terminal and to its session.log: a typed command's "
    "answer, and none of otto's frame, a lookalike of an END marker included"
)

#: The note of a direct login: the one every host makes.
DIRECT = f"{WATCHED}; logged in directly"

#: The note of a login as a user reached through a login proxy, on the proxied leg.
THROUGH_A_PROXY = f"{WATCHED}; logged in through a login proxy, which minted the proxy's markers"

#: What a container's note adds: the terminal holds more than the shell's bytes.
CONTAINER_TERMINAL = (
    "; a container's terminal also carries the log lines of opening its parent host, which "
    "are judged with the rest"
)


def applicable_cell(resolved: ResolvedCell) -> bool:
    """A container, an embedded board, or a unix host over a term a person logs in by.

    ``UNIX`` with a term in ``LOGIN_TERMS``, ``EMBEDDED``, or ``CONTAINER``. A
    board's answers are as good as a POSIX shell's for this: it prints a word
    it does not know back, its quotes removed, so a marker typed split comes
    back whole (:func:`~tests.conformance._login_session.split_word`). A proxied leg is
    in only where its lab entry declares a user reached through a proxy: the
    leg's own proxied session is built by the suite from a copy of the entry
    (``tests/conformance/_entry.py``, :func:`leg_entry`), which the
    command line never reads, so the proxied login the command line can make
    is ``--user`` as such a user, and an entry that declares none has no
    proxied login to make.

    A unix host's console that declares :data:`~otto.host.options.UNESCAPED_IAC` is out
    (:func:`~tests.conformance._login_session.cli_login_cell`). A board's is in: a login
    there sends no window size, the bytes such a console would hand to its guest.
    """
    if resolved.leg == PROXIED and not resolved.proxy_users:
        return False
    return resolved.family in (CONTAINER, EMBEDDED) or cli_login_cell(resolved)


def login_observable(resolved: ResolvedCell) -> str:
    """What *resolved*'s login item watches: which login it made, and a container's extra lines."""
    observable = THROUGH_A_PROXY if resolved.leg == PROXIED else DIRECT
    if resolved.family == CONTAINER:
        observable += CONTAINER_TERMINAL
    return observable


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
        reply = replied(capture, resolved_cell, token)
        answered(capture, resolved_cell, LOOKALIKE)
        code = leave(capture, resolved_cell)
    assert code == 0, f"{label}: the login ended with status {code}; {shown(capture)}"
    if resolved_cell.family == EMBEDDED:
        assert reply.echoed, f"{label}: the shell did not show what was typed; {shown(capture)}"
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
