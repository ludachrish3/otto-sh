"""What the ``terminal`` switch owes its caller: the mode it asked for, or a refusal by name.

``run`` and ``exec`` both take ``terminal``. Left unset, a command gets the
session the entry takes by default; ``terminal=True`` asks for a session with
a terminal, ``terminal=False`` for one without. Where the host cannot give
the mode asked for, otto refuses the value with
:class:`~otto.host.errors.UnsupportedOptionError`, naming it.

Each value is one item, and what it is owed is read off the cell's facts
(:func:`~tests.conformance._terminals.owed_mode`), never off otto. A second
contract asks that the default session keeps its mode while other values are
asked for on the same host.

What the command saw is read by the command itself: the vocabulary's
``terminal_read_command`` answers ``unread`` where there is no controlling
terminal, and the terminal's settings where there is one. A vocabulary with
no such command (the Zephyr shell) sends ``single_line_command`` instead, so
what is checked there is only that the call answered or was refused as owed.
"""

import contextlib
import dataclasses
import re
from collections.abc import Callable
from functools import partial

import pytest

from otto.host.errors import UnsupportedOptionError
from otto.host.host import BaseHost
from otto.result import CommandResult
from otto.utils import Status
from tests.conformance._entry import issue, opened
from tests.conformance._expected_at import refusal
from tests.conformance._framing import assert_single_line_answer
from tests.conformance._parts import assert_refused_because
from tests.conformance._resolved import ResolvedCell
from tests.conformance._sample import cell_label
from tests.conformance._terminals import (
    assert_refused_by_name,
    assert_the_refusal_judge_refuses,
    by_default,
    described,
    owed_mode,
    terminal_keyword,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.conformance]

UNREAD = "unread"
"""What ``terminal_read_command`` answers where the command has no controlling terminal."""

_SWITCH = "terminal-switch"
"""The row whose expected results say which values are refused."""

_SETTINGS = re.compile(r"(no)?echo (no)?icanon")
"""The shape of ``terminal_read_command``'s answer where it read a terminal."""

GIVEN = {"terminal": "a terminal", "none": "no terminal"}
"""Each mode in the words the observable and a failure say it with."""

ANSWERED = "answered"
"""What the observable says of a call whose mode no command could read."""

SEEN = frozenset(
    {
        "terminal unset: a terminal",
        "terminal unset: no terminal",
        "terminal unset: answered",
        "terminal=True: a terminal",
        "terminal=True: answered",
        "terminal=True: refused by name",
        "terminal=False: no terminal",
        "terminal=False: refused by name",
    }
)
"""Every observable an item can note, whole. The support matrix page tells its arms apart by
these, so they are written out here rather than only composed."""


def _probe(resolved: ResolvedCell) -> str:
    words = resolved.vocabulary
    return words.terminal_read_command or words.single_line_command


async def ask(host: BaseHost, resolved: ResolvedCell) -> CommandResult:
    """Send the probe with *resolved*'s ``terminal`` value."""
    return await issue(host, resolved, _probe(resolved), **terminal_keyword(resolved))


async def answered(host: BaseHost, resolved: ResolvedCell) -> CommandResult:
    """:func:`ask`, for a value that is owed an answer: a refusal of it is a failed check."""
    try:
        return await ask(host, resolved)
    except UnsupportedOptionError as refused:
        raise AssertionError(
            f"{cell_label(resolved)}: {described(resolved.terminal)} was refused, expected "
            f"{GIVEN[owed_mode(resolved)]}: {refused}"
        ) from refused


def judge(resolved: ResolvedCell, result: CommandResult) -> str:
    """Assert *result* shows the mode *resolved*'s value is owed; return the words for it."""
    owed, asked, words = owed_mode(resolved), described(resolved.terminal), resolved.vocabulary
    answer = result.output
    if words.terminal_read_command is None:
        assert_single_line_answer(answer, words, resolved.cell, f"the command sent with {asked}")
        return ANSWERED
    seen = "none" if answer == UNREAD else "terminal" if _SETTINGS.fullmatch(answer) else None
    assert seen is not None, (
        f"{cell_label(resolved)}: with {asked} `{words.terminal_read_command}` answered "
        f"{answer!r}, which reads neither a terminal nor {UNREAD!r}"
    )
    assert seen == owed, (
        f"{cell_label(resolved)}: with {asked} the command saw {GIVEN[seen]} ({answer!r}), "
        f"expected {GIVEN[owed]}"
    )
    return GIVEN[seen]


async def ask_for(host: BaseHost, resolved: ResolvedCell, value: bool) -> None:
    """Ask for *value* on *host*, given or refused: what an earlier call did to it."""
    with contextlib.suppress(UnsupportedOptionError):
        await ask(host, dataclasses.replace(resolved, terminal=value))


async def ask_for_every_value(host: BaseHost, resolved: ResolvedCell) -> None:
    """:func:`ask_for`, for each explicit value."""
    for value in (True, False):
        await ask_for(host, resolved, value)


@pytest.mark.entries("run", "exec")
@pytest.mark.terminals("unset", "on", "off")
@pytest.mark.observable(
    "whether `{words.terminal_read_command}` reads a terminal for a command sent with one "
    "value of `terminal`, or otto's refusal of the value by name"
)
async def test_a_command_sees_the_terminal_mode_it_asked_for(
    resolved_cell: ResolvedCell, note_observable: "Callable[[str], None]"
) -> None:
    """One value of ``terminal`` gives the command its mode, or is refused by name.

    An explicit value is asked for beside the default session, which a call opened first: it
    is a host in use that has to open another session, or refuse to. ``False`` is asked for
    after ``True`` as well, which must not have opened the way to it.
    """
    async with opened(resolved_cell) as host:
        if resolved_cell.terminal is not None:
            await ask(host, by_default(resolved_cell))
        if resolved_cell.terminal is False:
            await ask_for(host, resolved_cell, True)
        if refusal(resolved_cell, _SWITCH) is not None:
            await assert_refused_by_name(ask(host, resolved_cell), resolved_cell)
            seen = "refused by name"
        else:
            seen = judge(resolved_cell, await answered(host, resolved_cell))
    noted = f"{described(resolved_cell.terminal)}: {seen}"
    assert noted in SEEN, f"{cell_label(resolved_cell)}: {noted!r} is none of the observables"
    note_observable(noted)


@pytest.mark.entries("run", "exec")
@pytest.mark.observable(
    "whether `{words.terminal_read_command}` reads for the default session, after "
    "`terminal=True` and `terminal=False` were asked for on the same host, what it read before"
)
async def test_the_default_session_keeps_its_mode(
    resolved_cell: ResolvedCell, note_observable: "Callable[[str], None]"
) -> None:
    """Asking for another mode opens another session and changes nothing of the default one."""
    async with opened(resolved_cell) as host:
        judge(resolved_cell, await ask(host, resolved_cell))
        await ask_for_every_value(host, resolved_cell)
        seen = judge(resolved_cell, await ask(host, resolved_cell))
    note_observable(f"the default session after the explicit values: {seen}")


# ==========================================================================
# POSITIVE CONTROLS -- proof that each observable CAN GO RED on this cell
# ==========================================================================


def _answered(value: str, resolved: ResolvedCell) -> CommandResult:
    """A successful answer *value* to the probe: a wrong answer the control hands the judge."""
    return CommandResult(status=Status.Success, output=value, command=_probe(resolved), retcode=0)


def wrong_answer(resolved: ResolvedCell) -> CommandResult:
    """The answer a call owed *resolved*'s mode must not give: the other mode's reading, or,
    where no command reads the mode, an answer that is not the command's own."""
    if resolved.vocabulary.terminal_read_command is None:
        return _answered("otto-cf-answered", resolved)
    return _answered(UNREAD if owed_mode(resolved) == "terminal" else "noecho icanon", resolved)


def other_mode(resolved: ResolvedCell) -> "ResolvedCell | None":
    """*resolved*, asked for the mode it is not owed; ``None`` where the host refuses that one."""
    other = dataclasses.replace(resolved, terminal=owed_mode(resolved) != "terminal")
    return None if refusal(other, _SWITCH) else other


async def assert_the_judge_moves(host: BaseHost, resolved: ResolvedCell) -> None:
    """The judge of *resolved*'s mode refuses the wrong answer, and what *host* answers in its
    other mode where it has one, each for what it shows: a reading that never moves fails here."""
    readable = resolved.vocabulary.terminal_read_command is not None
    because = "the command saw" if readable else "the command sent with"
    wrong = [wrong_answer(resolved)]
    other = other_mode(resolved)
    if other is not None and readable:
        wrong.append(await ask(host, other))
    for answer in wrong:
        await assert_refused_because(
            partial(judge, resolved, answer), because, f"{cell_label(resolved)}: {answer.output!r}"
        )


@pytest.mark.entries("run", "exec")
@pytest.mark.terminals("unset", "on", "off")
@pytest.mark.positive_control("terminal-switch")
async def test_control_the_mode_reading_tells_a_terminal_from_none(
    resolved_cell: ResolvedCell,
) -> None:
    """The judge passes what the host answers in the mode owed, and fails every wrong answer.

    Where the value is owed a refusal, the refusal's judge is handed the default call, which
    the host accepts: it must say that nothing was refused.
    """
    async with opened(resolved_cell) as host:
        if refusal(resolved_cell, _SWITCH) is not None:
            await assert_the_refusal_judge_refuses(
                ask(host, by_default(resolved_cell)), resolved_cell
            )
            return
        judge(resolved_cell, await ask(host, resolved_cell))
        await assert_the_judge_moves(host, resolved_cell)


@pytest.mark.entries("run", "exec")
@pytest.mark.positive_control("terminal-switch-keeps-default")
async def test_control_a_default_session_that_changed_is_refused(
    resolved_cell: ResolvedCell,
) -> None:
    """After the same calls, a default session that answered in the other mode is refused.

    The wrong answer is the host's own where it has a session in the other mode.
    """
    async with opened(resolved_cell) as host:
        await ask_for_every_value(host, resolved_cell)
        judge(resolved_cell, await ask(host, resolved_cell))
        await assert_the_judge_moves(host, resolved_cell)
