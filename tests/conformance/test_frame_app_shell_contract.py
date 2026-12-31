"""What an application shell owes a person reading its replies: none of otto's frame.

The application-shell half of the frame contract. An
:class:`~otto.host.app_shell.AppShell` is launched inside otto's command
frame and then read by its own prompt, so the frame is typed around its
launch and must reach neither a reply that :meth:`~otto.host.app_shell.AppShell.cmd`
returns nor the console, ``console.log`` or ``verbose.log``. The shell is
``sh -i`` with a set prompt (:class:`tests._fixtures.app_shells.InteractiveSh`),
which answers the output contract's one-line and many-line cases
(:func:`~tests.conformance._frame_stimuli.shape_cases`) exactly; each is sent
once on a shell the host opens a session for and, as an item of its own, once on a
shell borrowing a named session the contract opened (on a base cell only: the
own-session shell already crosses the proxied leg's hop, and a second session there
would cross it again and prove the same frame twice). Where the lab declares the
``mysql`` user reached through a login proxy, an item asked for that login enters the shared
:class:`~tests._fixtures.app_shells.MySql` client as that user and
asks one query, whose reply is compared exactly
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

import dataclasses
import re
from collections.abc import Callable
from functools import partial

import pytest

from otto import AppShell
from otto.host.host import BaseHost
from otto.host.session import HostSession
from otto.result import CommandResult, ShellResult
from otto.testing import OutputCase
from otto.utils import Status
from tests._fixtures.app_shells import InteractiveSh, MySql
from tests.conformance._bed import BED_BUSYBOX
from tests.conformance._console_safety import opens_a_single_client_console
from tests.conformance._entry import UNIX, opened
from tests.conformance._frame_stimuli import (
    assert_a_spliced_marker_is_refused,
    assert_refused,
    minted_marker,
    minted_marker_case,
    shape_cases,
)
from tests.conformance._framing import clean, ids_since
from tests.conformance._mints import mint_mark
from tests.conformance._options import fresh_token
from tests.conformance._output_cases import mismatches
from tests.conformance._parts import assert_refused_because
from tests.conformance._resolved import ResolvedCell
from tests.conformance._sample import cell_label
from tests.conformance._vocabulary import OTTO_SENTINEL_PREFIX

pytestmark = [pytest.mark.asyncio, pytest.mark.conformance]

SESSION_NAME = "otto-cf-frame-app-shell"
"""The name of the named session the borrowed shell runs on."""

SHELL_SHAPES = ("one line", "many lines")
"""The output cases' shapes sent through each shell."""

PROMPT_WAIT_S = 30.0
"""How long a shell waits for its prompt: a launch on a proxied leg crosses a ``su``."""


def applicable_cell(resolved: ResolvedCell) -> bool:
    """Whether an application shell may be opened on *resolved*: a unix or BusyBox guest
    whose host may take a second client (:func:`opens_a_single_client_console`), asked for no
    account or for the one :class:`MySql` is launched as."""
    return (
        (resolved.family == UNIX or resolved.kind == BED_BUSYBOX)
        and not opens_a_single_client_console(resolved)
        and resolved.asked_login in (None, MySql.user)
    )


def shell_on(target: "BaseHost | HostSession") -> AppShell:
    """The ``sh -i`` shell on *target*: a host (a session of its own) or a borrowed session."""
    return InteractiveSh(target, timeout=PROMPT_WAIT_S)


def shell_cases(resolved: ResolvedCell, host: BaseHost) -> "list[OutputCase]":
    """The cases a shell is sent (:data:`SHELL_SHAPES`), by the contract and its control alike."""
    by_shape = shape_cases(resolved, host)
    return [by_shape[one] for one in SHELL_SHAPES]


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


def assert_mysql_answers(output: str, value: str, label: str) -> None:
    """*output* is the client's whole reply to a query whose one ``word`` is *value*."""
    why = mysql_mismatch(output, "word", value)
    assert why is None, f"{label}: the mysql client {why}"


def as_command_result(reply: ShellResult) -> CommandResult:
    """*reply* in the shape the output cases are compared in, with the cases' status of 0.

    A shell's reply carries no exit status of its own, so only its output is
    compared; the status is the one every case sent here ends with.
    """
    return CommandResult(
        status=Status.Success, output=reply.output, command=reply.command, retcode=0
    )


def assert_exact(got: "list[ShellResult]", cases: "list[OutputCase]", label: str) -> None:
    """Each reply of *got* is its case's, whole."""
    wrong = mismatches([as_command_result(one) for one in got], cases)
    assert not wrong, f"{label}: a reply is not exact: {wrong}"


async def assert_exact_replies(
    shell: AppShell, cases: "list[OutputCase]", resolved: ResolvedCell
) -> None:
    """Each of *cases*, sent through *shell*, comes back exact and carries no frame."""
    got = [clean(await shell.cmd(case.command), resolved, case.command) for case in cases]
    assert_exact(got, cases, cell_label(resolved))


_SEEN = (
    f"the exact reply of `sh -i` to the {' and '.join(SHELL_SHAPES)} cases on {{session}}: none "
    f"of otto's frame in a reply or in the console, console.log or verbose.log"
)
_SEEN_BY_MYSQL = (
    "the exact reply of the mysql client, launched as mysql, to one query: none of otto's frame "
    "in it or in the console, console.log or verbose.log"
)


@pytest.mark.entries("app_shell")
@pytest.mark.legs("proxied")
@pytest.mark.logins("unnamed", "proxy")
@pytest.mark.observable(
    "the reply of `sh -i` with a set prompt to a one-line and a many-line output case, on a "
    "shell with a session of its own, through AppShell.cmd: exact, and none of otto's frame in "
    "it or in the console, console.log or verbose.log; as the mysql proxy user the lab declares, "
    "one query's reply through the mysql client, the same way"
)
async def test_an_application_shell_keeps_the_frame_hidden(
    resolved_cell: ResolvedCell, note_observable: "Callable[[str], None]"
) -> None:
    """An application shell's replies come back exact and carry no frame.

    One item is one login's shell: ``sh -i`` as the session's own, and the mysql client as the
    account it is launched as.
    """
    async with opened(resolved_cell) as host:
        if resolved_cell.asked_login is not None:
            # The query's word is new on every run, so the note leaves it out: a cell's
            # observable has to read the same from one run to the next.
            token = fresh_token()
            query = f"SELECT '{token}' AS word;"
            async with MySql(host, timeout=PROMPT_WAIT_S) as sql:
                answer = clean(await sql.cmd(query), resolved_cell, query)
            assert_mysql_answers(answer.output, token, f"{cell_label(resolved_cell)}: `{query}`")
            note_observable(_SEEN_BY_MYSQL)
            return
        cases = shell_cases(resolved_cell, host)
        async with shell_on(host) as own:
            await assert_exact_replies(own, cases, resolved_cell)
    note_observable(_SEEN.format(session="its own session"))


@pytest.mark.entries("app_shell")
@pytest.mark.observable(
    "the reply of `sh -i` with a set prompt to a one-line and a many-line output case, on a "
    "shell borrowing a named session, through AppShell.cmd: exact, and none of otto's frame in "
    "it or in the console, console.log or verbose.log"
)
async def test_an_application_shell_on_a_borrowed_session_keeps_the_frame_hidden(
    resolved_cell: ResolvedCell, note_observable: "Callable[[str], None]"
) -> None:
    """The same of a shell that borrows a named session the contract opened."""
    async with opened(resolved_cell) as host:
        cases = shell_cases(resolved_cell, host)
        async with host.open_session(SESSION_NAME) as session, shell_on(session) as borrowed:
            await assert_exact_replies(borrowed, cases, resolved_cell)
    note_observable(_SEEN.format(session="a borrowed named session"))


# ==========================================================================
# POSITIVE CONTROL -- proof that this observable CAN GO RED on this cell
# ==========================================================================


_LEAK = (
    "the control has the application shell print a marker minted in the item, to prove the "
    "value check refuses it and the console, console.log and verbose.log each show it"
)


async def _assert_a_frame_is_seen_through(
    shell: AppShell, cases: "list[OutputCase]", resolved: ResolvedCell, mark: int
) -> None:
    """Each of *cases*, those of the contract, through *shell*: their replies exact, and refused
    with only the last one wrong; the first reply with a BEGIN line of an id the session minted
    spliced in, which :func:`~tests.conformance._framing.clean` must refuse; and the plant of a
    marker minted in this item, which ``clean`` must refuse and the item's frame verdict
    requires in the console, ``console.log`` and ``verbose.log``. Nothing is written on the
    far side.
    """
    label = cell_label(resolved)
    got = [clean(await shell.cmd(case.command), resolved, case.command) for case in cases]
    assert_exact(got, cases, label)
    longer = dataclasses.replace(got[-1], output=f"{got[-1].output}x")
    judge = partial(assert_exact, [*got[:-1], longer], cases, label)
    await assert_refused_because(judge, "a reply is not exact", label)
    assert_a_spliced_marker_is_refused(
        as_command_result(got[0]), cases[0].command, resolved, ids_since(mark)
    )
    injected = minted_marker_case(resolved.vocabulary)

    async def printed() -> None:
        clean(await shell.cmd(injected.command), resolved, injected.command)

    await assert_refused(printed(), label, "the minted marker the application shell printed")


async def assert_the_mysql_judge_refuses(reply: str, token: str, label: str) -> None:
    """The judge of the client's *reply* takes it as *token*'s, and refuses it as another
    word's and with each other thing it reads wrong alone."""
    assert_mysql_answers(reply, token, label)
    lines = reply.split("\n")
    header = lines[1].replace("word", "work")
    wrong = {
        "another word": (reply, fresh_token()),
        "a reply with no row count": ("\n".join([*lines[:5], "", ""]), token),
        "a reply with another column": ("\n".join([lines[0], header, *lines[2:]]), token),
        "a reply whose last line is not empty": (f"{reply}x", token),
        "a reply with a line after its last": (f"{reply}\nx", token),
        "a reply with another first line": ("\n".join(["x", *lines[1:]]), token),
    }
    for what, (output, value) in wrong.items():
        await assert_refused_because(
            partial(assert_mysql_answers, output, value, label), "not the table", what
        )


async def _assert_a_frame_is_seen_through_mysql(
    host: BaseHost, resolved: ResolvedCell, mark: int
) -> None:
    """The same through the mysql client, by its own judge: one query's reply, exact, and
    refused as another word's, and with each other thing the judge reads of it wrong; that
    reply with a BEGIN line spliced in; and a marker minted in this item, which the query joins
    from two halves, so that the echo of what was typed is not it.
    """
    label, token = cell_label(resolved), fresh_token()
    query = f"SELECT '{token}' AS word;"
    async with MySql(host, timeout=PROMPT_WAIT_S) as sql:
        got = clean(await sql.cmd(query), resolved, query)
        await assert_the_mysql_judge_refuses(got.output, token, label)
        assert_a_spliced_marker_is_refused(as_command_result(got), query, resolved, ids_since(mark))
        marker = minted_marker()
        prefix, rest = marker[: len(OTTO_SENTINEL_PREFIX)], marker[len(OTTO_SENTINEL_PREFIX) :]
        injected = f"SELECT CONCAT('{prefix}', '{rest}') AS word;"

        async def printed() -> None:
            clean(await sql.cmd(injected), resolved, injected)

        await assert_refused(printed(), label, "the minted marker the mysql client printed")


@pytest.mark.entries("app_shell")
@pytest.mark.legs("proxied")
@pytest.mark.logins("unnamed", "proxy")
@pytest.mark.positive_control("frame-app-shell")
@pytest.mark.frame_leak_expected(_LEAK)
async def test_control_a_frame_in_an_application_shell_is_refused_and_seen_in_every_sink(
    resolved_cell: ResolvedCell,
) -> None:
    """The contract's control, through the ``cmd`` of the item's own shell: ``sh -i`` on a
    session of its own, or the mysql client."""
    mark = mint_mark()
    async with opened(resolved_cell) as host:
        if resolved_cell.asked_login is not None:
            await _assert_a_frame_is_seen_through_mysql(host, resolved_cell, mark)
            return
        cases = shell_cases(resolved_cell, host)
        async with shell_on(host) as shell:
            await _assert_a_frame_is_seen_through(shell, cases, resolved_cell, mark)


@pytest.mark.entries("app_shell")
@pytest.mark.positive_control("frame-app-shell-borrowed")
@pytest.mark.frame_leak_expected(_LEAK)
async def test_control_a_frame_in_a_borrowed_sessions_shell_is_refused_and_seen_in_every_sink(
    resolved_cell: ResolvedCell,
) -> None:
    """The contract's control, through ``cmd`` of a shell on a borrowed named session."""
    mark = mint_mark()
    async with opened(resolved_cell) as host:
        cases = shell_cases(resolved_cell, host)
        async with host.open_session(SESSION_NAME) as session, shell_on(session) as shell:
            await _assert_a_frame_is_seen_through(shell, cases, resolved_cell, mark)
