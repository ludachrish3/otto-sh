"""What an application shell owes a person reading its replies: none of otto's frame.

The application-shell half of the frame contract. An
:class:`~otto.host.app_shell.AppShell` is launched inside otto's command
frame and then read by its own prompt, so the frame is typed around its
launch and must reach neither a reply that :meth:`~otto.host.app_shell.AppShell.cmd`
returns nor the console, ``console.log`` or ``verbose.log``. The shell is
``sh -i`` with a set prompt (:class:`tests._fixtures.app_shells.InteractiveSh`),
which answers the output contract's one-line and many-line cases
(:func:`~tests.conformance._frame_stimuli.shape_cases`) exactly; each is sent
once on a shell the host opens a session for and, on a base cell, once on a
shell borrowing a named session the contract opened (the proxied leg asks
the own-session shell only: it already crosses the leg's hop, and the lane's
time is short). Where the lab declares the ``mysql`` user reached through a
login proxy, the shared :class:`~tests._fixtures.app_shells.MySql` client is
entered as that user and asked one query, whose reply is compared exactly
but for the timing of its row-count line (:func:`mysql_mismatch`).

Only ``cmd`` is asked here; the rest of what an application shell owes is
another contract's.

The domain (:func:`applicable_cell`) is the unix and BusyBox-guest cells
whose host may take a second client. A shell needs a session of its own or a
borrowed named one, and on a console that serves one client either is a
second connection the product refuses (``test_frame_session_contract.py``
says why the contract does not dial it). The local and BusyBox-artifact
cells are outside: the artifact's applets are on the ``PATH`` of the ``run``
session only, so ``sh`` in a shell's own session there is the runner's shell
and would prove nothing about a BusyBox userland, and the local cell is the
runner itself.

Not to be confused with :mod:`otto.testing.conformance`, which asserts that
pluggable backend interfaces conform. This tree is about host contracts.
"""

import re
from collections.abc import Callable

import pytest

from otto import AppShell
from otto.host.host import BaseHost
from otto.host.session import HostSession
from otto.result import CommandResult, ShellResult
from otto.utils import Status
from tests._fixtures.app_shells import InteractiveSh, MySql
from tests.conformance._bed import BED_BUSYBOX
from tests.conformance._console_safety import opens_a_single_client_console
from tests.conformance._entry import UNIX, opened
from tests.conformance._frame_stimuli import (
    assert_a_spliced_marker_is_refused,
    assert_refused,
    minted_marker_case,
    shape_cases,
)
from tests.conformance._framing import clean, ids_since
from tests.conformance._mints import mint_mark
from tests.conformance._options import fresh_token
from tests.conformance._output_cases import mismatches
from tests.conformance._resolved import ResolvedCell
from tests.conformance._sample import cell_label

pytestmark = [pytest.mark.asyncio, pytest.mark.conformance]

SESSION_NAME = "otto-cf-frame-app-shell"
"""The name of the named session the borrowed shell runs on."""

SHELL_SHAPES = ("one line", "many lines")
"""The output cases' shapes sent through each shell."""

PROMPT_WAIT_S = 30.0
"""How long a shell waits for its prompt: a launch on a proxied leg crosses a ``su``."""


def applicable_cell(resolved: ResolvedCell) -> bool:
    """Whether an application shell may be opened on *resolved*: a unix or BusyBox guest
    whose host may take a second client (:func:`opens_a_single_client_console`)."""
    return (resolved.family == UNIX or resolved.kind == BED_BUSYBOX) and (
        not opens_a_single_client_console(resolved)
    )


def shell_on(target: "BaseHost | HostSession") -> AppShell:
    """The ``sh -i`` shell on *target*: a host (a session of its own) or a borrowed session."""
    return InteractiveSh(target, timeout=PROMPT_WAIT_S)


def borrows_a_session(resolved: ResolvedCell) -> bool:
    """Whether the borrowed-session shell is asked: on a base cell, not on the proxied leg.

    The leg's own-session shell already crosses its hop; a second session there
    would cross it again and prove the same frame twice.
    """
    return not resolved.leg


#: The line the mysql client ends a one-row reply with; its timing is the one part otto
#: does not choose.
MYSQL_ROW_COUNT = re.compile(r"1 row in set \(\d+\.\d+ sec\)")


def mysql_mismatch(output: str, column: str, value: str) -> "str | None":
    """Why *output* is not the client's table of one *column* holding *value*; ``None`` if it is.

    The five table lines are compared exactly, the row-count line by
    :data:`MYSQL_ROW_COUNT`, since its timing varies, and then the empty line
    the client ends its reply with (measured on the bed, 2026-12-11).
    """
    width = max(len(column), len(value))
    rule = f"+{'-' * (width + 2)}+"
    table = [rule, f"| {column.ljust(width)} |", rule, f"| {value.ljust(width)} |", rule]
    lines = output.split("\n")
    if (
        lines[:5] == table
        and len(lines) == 7
        and MYSQL_ROW_COUNT.fullmatch(lines[5])
        and lines[6] == ""
    ):
        return None
    return f"answered {output!r}, not the table {table!r}, a row count and an empty line"


def reached_by_mysql(resolved: ResolvedCell) -> bool:
    """Whether the lab declares :class:`MySql`'s user as reached through a proxy here."""
    return any(proxy.login == MySql.user for proxy in resolved.proxy_users)


@pytest.mark.entries("run")
@pytest.mark.legs("proxied")
@pytest.mark.observable(
    "the reply of `sh -i` with a set prompt to a one-line and a many-line output case, on a "
    "shell with a session of its own and on one borrowing a named session, through "
    "AppShell.cmd: exact, and none of otto's frame in it or in the console, console.log or "
    "verbose.log; and, where the lab declares the mysql proxy user, one query's reply "
    "through the mysql client as that user, with none of the frame"
)
async def test_an_application_shell_keeps_the_frame_hidden(
    resolved_cell: ResolvedCell, note_observable: "Callable[[str], None]"
) -> None:
    """An application shell's replies come back exact and carry no frame, on both kinds of session.

    Declared ``@pytest.mark.entries("run")`` for the projection only: an
    application shell is not reached through ``run`` or ``exec``.
    """
    label = cell_label(resolved_cell)
    async with opened(resolved_cell) as host:
        by_shape = shape_cases(resolved_cell, host)
        cases = [by_shape[shape] for shape in SHELL_SHAPES]
        async with shell_on(host) as own:
            on_own = [
                clean(await own.cmd(case.command), resolved_cell, case.command) for case in cases
            ]
        replies = {"own session": on_own}
        if borrows_a_session(resolved_cell):
            async with host.open_session(SESSION_NAME) as session, shell_on(session) as borrowed:
                replies["borrowed session"] = [
                    clean(await borrowed.cmd(case.command), resolved_cell, case.command)
                    for case in cases
                ]
        query = None
        if reached_by_mysql(resolved_cell):
            token = fresh_token()
            query = f"SELECT '{token}' AS word;"
            async with MySql(host, timeout=PROMPT_WAIT_S) as sql:
                answer = clean(await sql.cmd(query), resolved_cell, query)
            why = mysql_mismatch(answer.output, "word", token)
            assert why is None, f"{label}: `{query}` {why}"
    wrong = [
        f"{where}: {why}"
        for where, got in replies.items()
        for why in mismatches([as_command_result(one) for one in got], cases)
    ]
    assert not wrong, f"{label}: {wrong}"
    note_observable(
        f"the exact reply of `sh -i` to the {' and '.join(SHELL_SHAPES)} cases on "
        f"{' and on a '.join(replies)}"
        # The query's word is new on every run, so it is left out: a cell's
        # observable has to read the same from one run to the next.
        + (", and the mysql client's reply to one query as mysql" if query else "")
        + ": none of otto's frame in a reply or in the console, console.log or verbose.log"
    )


def as_command_result(reply: ShellResult) -> CommandResult:
    """*reply* in the shape the output cases are compared in, with the cases' status of 0.

    A shell's reply carries no exit status of its own, so only its output is
    compared; the status is the one every case sent here ends with.
    """
    return CommandResult(
        status=Status.Success, output=reply.output, command=reply.command, retcode=0
    )


# ==========================================================================
# POSITIVE CONTROL -- proof that this observable CAN GO RED on this cell
# ==========================================================================


@pytest.mark.entries("run")
@pytest.mark.legs("proxied")
@pytest.mark.positive_control("frame-app-shell")
@pytest.mark.frame_leak_expected(
    "the control has the application shell print a marker minted in the item, to prove the "
    "value check refuses it and the console, console.log and verbose.log each show it"
)
async def test_control_a_frame_in_an_application_shell_is_refused_and_seen_in_every_sink(
    resolved_cell: ResolvedCell,
) -> None:
    """The contract's control, through ``sh -i``'s ``cmd`` on a session of its own.

    Three lines: the one-line case, exact; that reply with a BEGIN line of
    an id the session minted spliced in, which
    :func:`~tests.conformance._framing.clean` must refuse; and the plant of a
    marker minted in this item, which ``clean`` must refuse and the item's
    frame verdict requires in the console, ``console.log`` and
    ``verbose.log``. Nothing is written on the far side.
    """
    label = cell_label(resolved_cell)
    mark = mint_mark()
    async with opened(resolved_cell) as host:
        one_line = shape_cases(resolved_cell, host)["one line"]
        async with shell_on(host) as shell:
            got = as_command_result(
                clean(await shell.cmd(one_line.command), resolved_cell, one_line.command)
            )
            assert mismatches([got], [one_line]) == [], f"{label}: {got.output!r}"
            assert_a_spliced_marker_is_refused(
                got, one_line.command, resolved_cell, ids_since(mark)
            )
            injected = minted_marker_case(resolved_cell.vocabulary)

            async def printed() -> None:
                clean(await shell.cmd(injected.command), resolved_cell, injected.command)

            await assert_refused(
                printed(), label, "the minted marker the application shell printed"
            )
