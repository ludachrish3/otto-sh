"""What a dry run owes every entry: it reaches no device and answers one shape.

Under a dry run (``otto -n``, ``OttoContext.policy.dry_run``) ``run`` and
``exec`` decline: they contact nothing and return a
:class:`~otto.result.NotRunResult` -- ``Status.NotRun``, ``retcode == -1``,
``command`` the line a live call would type, and an ``output`` that
raises :exc:`~otto.result.CommandNotRunError`
(``docs/extend/dry-run-contract.md``).

The contract issues a command with a durable effect
(:attr:`~tests.conformance._vocabulary.Vocabulary.leave_mark_template`) on an
OPENED host, with the dry run entered around that one call only, then leaves
the dry run and asks the device, live, whether the effect is there
(:attr:`~tests.conformance._vocabulary.Vocabulary.mark_left_template`). A
warm host is the case a dry run could get wrong: its session is open and a
command written to it would run, so the contract first issues one live
command through the same entry. That a cold host opens no connection is a
unit test (``tests/unit/host/test_dry_run.py``).

The comparison is :func:`dry_run_mismatch`, shared by the contract and its
control so the control proves the very comparison the contract makes.

WHAT THIS CONTRACT IS ABOUT, declared rather than assumed: see
:func:`applicable_cell`.
"""

import contextlib
import dataclasses

import pytest

from otto.result import CommandNotRunError, CommandResult
from otto.utils import Status
from tests._fixtures.active_context import active_context
from tests.conformance._entry import issue, opened
from tests.conformance._marks import mark_answer, mark_for, mark_is_there, mark_removed
from tests.conformance._resolved import ResolvedCell
from tests.conformance._sample import cell_label

pytestmark = [pytest.mark.asyncio, pytest.mark.conformance]


def applicable_cell(resolved: ResolvedCell) -> bool:
    """A shell with a command whose effect a later one reads back (``leave_mark_template``).

    A vocabulary with no ``leave_mark_template`` has no stock command whose
    effect a later one reads back, so the device-side witness has no stimulus
    there. The dry run itself is otto's own code on every host; the embedded
    stand-in is ``tests/unit/host/test_dry_run.py``'s
    ``TestADryRunOnAnOpenedEmbeddedHostWritesNothing``.
    """
    return resolved.vocabulary.leave_mark_template is not None


def dry_run_mismatch(result: CommandResult, left: CommandResult, command: str) -> "str | None":
    """Why *result* and the device's *left* answer are not a dry run's; ``None`` if they are.

    *result* is the call that issued *command*; *left* the live check for its
    mark afterwards.
    """
    wrong = []
    found = mark_answer(left)
    if found is None:
        wrong.append(
            f"the live check answered neither present nor absent (status={left.status!r}, "
            f"retcode={left.retcode}, timed_out={left.timed_out})"
        )
    elif found:
        wrong.append("the device carries the mark, so the command ran")
    shape = (result.status, result.retcode, result.command)
    if shape != (Status.NotRun, -1, command):
        wrong.append(f"the result is {shape!r}, not (NotRun, -1, {command!r})")
    else:
        try:
            _ = result.output
            wrong.append("reading its output did not raise CommandNotRunError")
        except CommandNotRunError:
            pass
    return "; ".join(wrong) or None


@dataclasses.dataclass(frozen=True)
class _Issued:
    """One leave-then-check round on a cell."""

    result: CommandResult
    """The call that issued :attr:`command`."""

    left: CommandResult
    """The live check for its mark, afterwards."""

    command: str
    """The leave command as issued."""


async def _issue_and_check(resolved: ResolvedCell, *, dry: bool) -> _Issued:
    """Leave a mark (under a dry run when *dry*), then ask the device, live, for it.

    The dry run covers the one leave call: the host is opened, and the mark
    checked and removed, outside it. Before it, the check is issued live
    through the same entry, so the session the leave
    call would use is open and writable when the dry run begins (a host's
    sessions open on first use), and the mark is asserted absent.
    """
    mark = mark_for(resolved, "dry-run")
    declined = active_context(dry_run=True) if dry else contextlib.nullcontext()
    async with opened(resolved) as host, mark_removed(host, resolved, mark):
        assert not await mark_is_there(host, resolved, mark), (
            f"{cell_label(resolved)}: {mark.path} was there before the command was issued"
        )
        with declined:
            result = await issue(host, resolved, mark.leave)
        found = await issue(host, resolved, mark.check)
    return _Issued(result, found, mark.leave)


@pytest.mark.entries("run", "exec")
@pytest.mark.observable(
    "CommandResult.status, .retcode, .command and .value of a command that leaves "
    "a file at a fresh scratch path, issued under a dry run on an opened host, and whether "
    "that file is there when the host is asked live afterwards"
)
async def test_a_dry_run_reaches_no_device_and_returns_one_shape(
    resolved_cell: ResolvedCell,
) -> None:
    """The device never sees the command, and the result is the one dry-run shape."""
    issued = await _issue_and_check(resolved_cell, dry=True)
    why = dry_run_mismatch(issued.result, issued.left, issued.command)
    assert why is None, f"{cell_label(resolved_cell)}: {why}"


# ==========================================================================
# POSITIVE CONTROL -- proof that this observable CAN GO RED on this cell
# ==========================================================================
# See `tests/conformance/_controls.py`. Same `entries` marker as the contract:
# the collator judges a control's cells by the control's own marker.


@pytest.mark.entries("run", "exec")
@pytest.mark.positive_control("exec-dry-run")
async def test_control_a_command_issued_live_leaves_its_mark(resolved_cell: ResolvedCell) -> None:
    """Without the dry run the device carries the mark, and the comparison refuses it."""
    issued = await _issue_and_check(resolved_cell, dry=False)
    label = cell_label(resolved_cell)
    assert issued.left.retcode == 0, (
        f"{label}: a live `{issued.command}` left no mark the live check can find, so "
        f"the contract's check could never see a command that ran"
    )
    why = dry_run_mismatch(issued.result, issued.left, issued.command)
    assert "the device carries the mark" in (why or ""), (
        f"{label}: the comparison did not see the mark of a command that ran: {why}"
    )
