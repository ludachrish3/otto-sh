"""A long ``exec`` gives its own result: a 4,000-character command answers as a short one does.

The command is a no-op padded to exactly 4,000 characters, then the
vocabulary's coded answer (:func:`~tests.conformance._answer.traced_case`): a
``printf`` of a fresh token and an exit code no other call has. The token and
the code come last, so a command the line cut short loses them. The call is
judged in four parts, each on its own: it ``returned`` (otto did not refuse
it for its length), it did not run out of time (``timeout``), its ``value``
is exactly the token and its exit ``code`` is the command's. A ``follow-up``
short ``exec`` on the same host must then give exactly its own answer
(:func:`~tests.conformance._answer.follow_up`). Each call goes through
``issue``.

Only otto's refusal of a line the terminal would cut (the
``run-command-line-length`` record) fails the ``returned`` part
(:func:`cut_line_refusal`); any other error propagates as itself, outside
every part, so it is never read as that refusal.

The domain is the bed's BusyBox ``ssh`` cell and every cell that runs on the
runner, where hosts that take the long command show the instrument passing a
host that answers (:func:`applicable_cell`).
"""

from types import SimpleNamespace
from typing import Any

import asyncssh
import pytest

from otto.errors import OttoError
from otto.host.errors import HostUnreachableError, UnsupportedOnUserlandError
from otto.host.session import ShellSession
from otto.host.userland import gap_for
from otto.result import CommandResult
from otto.testing import OutputCase
from tests.conformance._answer import (
    assert_codes,
    assert_own_answer,
    assert_own_value,
    follow_up,
    traced_case,
)
from tests.conformance._cells import RUNNER_LOCAL_KINDS
from tests.conformance._entry import EXEC, issue, opened
from tests.conformance._halves import refuses
from tests.conformance._known_failure import KnownFailure
from tests.conformance._options import completed, fresh_token
from tests.conformance._parts import Parts, parts_failed
from tests.conformance._resolved import ResolvedCell
from tests.conformance._sample import cell_label
from tests.conformance._sinks import KnownLeak

pytestmark = [pytest.mark.asyncio, pytest.mark.conformance]

LONG = 4000
"""The length of the long command, in characters."""

BUSYBOX = "bb1350"
"""The bed's BusyBox host this contract is about, reached over ``ssh`` through ``exec``."""

RETURNED, TIMEOUT, VALUE, CODE, FOLLOW_UP = "returned", "timeout", "value", "code", "follow-up"
"""The item's parts."""

LINE_CUT = "run-command-line-length"
"""The userland record otto refuses a line the terminal would cut with."""

OTHER_RECORD = "daemon-launch"
"""Another record otto refuses with: its refusal is never the line-cut one."""

_ITEM = "test_a_4000_character_exec_gives_its_own_result"


def on_busybox_ssh(resolved: ResolvedCell) -> bool:
    """Whether *resolved* is the bed's BusyBox host over ``ssh``, through ``exec`` with no hook.

    Said by the element, the entry and the opener its venue sets for its ``ssh`` cells alone
    (``open_shell_host``), never by the label: the label also holds the transfer, which a
    command does not use.
    """
    return (
        resolved.cell.element == BUSYBOX
        and resolved.entry == EXEC
        and resolved.open_shell_host is not None
        and not resolved.hooked
    )


def applicable_cell(resolved: ResolvedCell) -> bool:
    """BusyBox over ``ssh``, and every cell that runs on the runner.

    The runner's cells all take the long command, so they show the check
    passing a host that answers, and any draw without the bed holds one. The
    cell's own kind decides, not the venue of the run, so the domain reads
    the same wherever it is asked for.
    """
    return on_busybox_ssh(resolved) or resolved.kind in RUNNER_LOCAL_KINDS


def asked_parts(resolved: ResolvedCell, test_name: str) -> "list[str]":
    """Every part *test_name* asks on *resolved*."""
    return [RETURNED, TIMEOUT, VALUE, CODE, FOLLOW_UP]


def expected_item_failure(resolved: ResolvedCell, test_name: str) -> "KnownFailure | None":
    """On BusyBox over ``ssh`` the long command is refused before it is sent."""
    if on_busybox_ssh(resolved) and test_name == _ITEM:
        return KnownFailure(
            reason=(
                "a 4000-character exec is refused before it is sent, "
                "UnsupportedOnUserlandError over the terminal's 4095-character line (#1223)"
            ),
            raises=parts_failed(RETURNED),
        )
    return None


def expected_frame_leak(resolved: ResolvedCell, test_name: str) -> "KnownLeak | None":
    """No item here is known to leak otto's frame."""
    return None


def long_case(resolved: ResolvedCell, token: str) -> OutputCase:
    """The coded answer for *token*, after a no-op that pads the command to :data:`LONG`."""
    answer = traced_case(resolved, token, 0)
    head, tail = ": ", f"; {answer.command}"
    command = head + "a" * (LONG - len(head) - len(tail)) + tail
    assert len(command) == LONG, f"the long command is {len(command)} characters, not {LONG}"
    return OutputCase(
        id=f"long {token}", command=command, writes=answer.writes, retcode=answer.retcode
    )


def _record(surface: str):
    """otto's userland record for *surface*; it must exist."""
    gap = gap_for(surface)
    assert gap is not None, f"otto declares no {surface!r} record"
    return gap


def cut_line_refusal(error: BaseException) -> bool:
    """Whether *error* is otto's refusal of a line the terminal would cut.

    Read off the record's own rendering: the refusal carries no field naming
    its record, and its message is rendered from the record
    (``UnsupportedOnUserlandError.for_gap``), so the record's part of it is
    the same wherever it fires.
    """
    rendered = str(UnsupportedOnUserlandError.for_gap(_record(LINE_CUT)))
    return isinstance(error, UnsupportedOnUserlandError) and str(error).endswith(
        rendered.removeprefix("nothing was attempted")
    )


async def asked(
    host, resolved: ResolvedCell, command: str, **kwargs: Any
) -> "CommandResult | UnsupportedOnUserlandError":
    """*command*'s value through ``issue``, or otto's refusal of a line the terminal would cut.

    Any other error is raised as itself.
    """
    try:
        return await issue(host, resolved, command, **kwargs)
    except UnsupportedOnUserlandError as refused:
        if not cut_line_refusal(refused):
            raise
        return refused


def judge_returned(got: "CommandResult | OttoError", label: str) -> None:
    """The call returned a value: otto did not refuse it."""
    assert not isinstance(got, OttoError), f"{label}: the {LONG}-character exec was refused: {got}"


def judge_timeout(got: CommandResult, label: str) -> None:
    """The call did not run out of time."""
    assert completed(got), f"{label}: the {LONG}-character exec timed out: {got.output!r}"


def judge_long(
    got: "CommandResult | OttoError", case: OutputCase, parts: Parts, label: str
) -> None:
    """Judge the long call in its parts; a refused call is judged for nothing else."""
    with parts.bounded(RETURNED):
        judge_returned(got, label)
    if isinstance(got, OttoError):
        parts.leave(TIMEOUT, VALUE, CODE, after=[RETURNED])
        return
    with parts.bounded(TIMEOUT):
        judge_timeout(got, label)
    with parts.bounded(VALUE):
        assert_own_value(got, case=case, label=label)
    with parts.bounded(CODE):
        assert_codes([(case, got)], label)


@pytest.mark.entries("exec")
@pytest.mark.observable(
    "for a 4000-character `exec` whose coded answer comes last: whether it returned, "
    "timed out, answered exactly its token and exited with its own code, then whether a "
    "short follow-up `exec` answers exactly its own token"
)
async def test_a_4000_character_exec_gives_its_own_result(resolved_cell: ResolvedCell) -> None:
    """The long command's own result, then a follow-up's; a part each."""
    label = cell_label(resolved_cell)
    parts = Parts(label, asked_parts(resolved_cell, _ITEM))
    case = long_case(resolved_cell, fresh_token())
    async with opened(resolved_cell) as host:
        judge_long(await asked(host, resolved_cell, case.command), case, parts, label)
        after = follow_up(resolved_cell, fresh_token())
        got = await issue(host, resolved_cell, after.command)
        with parts.bounded(FOLLOW_UP):
            assert_own_answer(got, resolved=resolved_cell, case=after, label=label)
    parts.finish()


class _Raises:
    """A host whose every ``exec`` raises *error*: what :func:`asked` does with it."""

    def __init__(self, error: BaseException) -> None:
        self._error = error

    async def exec(self, *_args: Any, **_kwargs: Any) -> CommandResult:
        raise self._error


async def _taken_for_the_break(error: BaseException, resolved: ResolvedCell) -> bool:
    """Whether :func:`asked` returns *error* as the refusal, rather than raising it."""
    try:
        got = await asked(_Raises(error), resolved, "true")
    except type(error) as raised:
        # Raised as itself: not taken. Another error of its class would be a fault here.
        return raised is not error
    return got is error


# ==========================================================================
# POSITIVE CONTROL -- proof that this observable CAN GO RED on this cell
# ==========================================================================


@pytest.mark.entries("exec")
@pytest.mark.positive_control("failure-long-exec")
async def test_control_a_lost_connection_is_refused(resolved_cell: ResolvedCell) -> None:
    """Each part's judge passes the cell's own answer and refuses what it must not pass.

    The judged call is the long command itself on a cell where it is not known
    to break, and a short one where it is. A lost connection, as the shell
    session renders it (``_lost_result``, which no public path produces on
    demand), is refused by the value and code judges; the line-cut refusal by
    the ``returned`` judge; a call the cell timed out by the ``timeout``
    judge; and the cell's own answer to another call by the value and code
    judges. A call is asked before the judged one, so a cell that answers the
    call before is seen. Only the line-cut refusal is taken for the known
    break: another of otto's errors, and the same error class for another
    reason, are raised as themselves.
    """
    label = cell_label(resolved_cell)
    words = resolved_cell.vocabulary
    assert words.long_running_command is not None
    known_broken = expected_item_failure(resolved_cell, _ITEM) is not None
    token = fresh_token()
    case = traced_case(resolved_cell, token, 0) if known_broken else long_case(resolved_cell, token)
    other = follow_up(resolved_cell, fresh_token())
    lost = ShellSession._lost_result(
        SimpleNamespace(), case.command, asyncssh.ConnectionLost("gone")
    )
    line_cut = UnsupportedOnUserlandError.for_gap(
        _record(LINE_CUT), host="h", attempted="a long line"
    )
    async with opened(resolved_cell) as host:
        before = await asked(host, resolved_cell, other.command)
        own = await asked(host, resolved_cell, case.command)
        timed_out = await asked(host, resolved_cell, words.long_running_command, timeout=0.5)
    assert isinstance(before, CommandResult), f"{label}: a short exec was refused: {before}"
    assert isinstance(own, CommandResult), f"{label}: the judged exec was refused: {own}"
    assert isinstance(timed_out, CommandResult), f"{label}: a timed exec was refused: {timed_out}"
    assert_own_value(before, case=other, label=label)
    judge_returned(own, label)
    judge_timeout(own, label)
    assert_own_value(own, case=case, label=label)
    assert_codes([(case, own)], label)
    assert not completed(timed_out), f"{label}: the long-running exec did not time out"
    refusals = {
        "a lost connection's value": lambda: assert_own_value(lost, case=case, label=label),
        "a lost connection's code": lambda: assert_codes([(case, lost)], label),
        "the line-cut refusal": lambda: judge_returned(line_cut, label),
        "a timed-out call": lambda: judge_timeout(timed_out, label),
        "another call's value": lambda: assert_own_value(own, case=other, label=label),
        "another call's code": lambda: assert_codes([(other, own)], label),
    }
    passed = [what for what, judge in refusals.items() if not await refuses(judge)]
    assert not passed, f"{label}: the judges passed {passed}"
    assert await _taken_for_the_break(line_cut, resolved_cell), (
        f"{label}: the line-cut refusal was not taken for the known break"
    )
    others = {
        "an unreachable host": HostUnreachableError("h: unreachable"),
        "another record's refusal": UnsupportedOnUserlandError.for_gap(
            _record(OTHER_RECORD), host="h", attempted="a long line"
        ),
    }
    taken = [
        what for what, error in others.items() if await _taken_for_the_break(error, resolved_cell)
    ]
    assert not taken, f"{label}: {taken} were taken for the known break"
