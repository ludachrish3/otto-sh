"""A command stopped in a container is gone before the follow-up, and the container answers.

A container's ``exec`` runs as a ``docker exec`` on its parent's session, so
the stop a timeout or a cancel gets is the parent's
(``ShellSession._stop_interrupted_command``). That stop must reach the
command inside the container: a witnessed command (the cancel contract's
stimulus, :func:`~tests.conformance.test_cancel_contract.cancel_stimulus`) is
first timed out, then, in a second witness, cancelled once it started, and
each time the witness inside the container must read the command stopped
within the cancel contract's bound. A ``follow-up`` ``printf`` of a fresh
token must then answer exactly its token with exit 0.

The witness is observed outside the part it is judged in: a witness that was
never written, or an observation that failed, fails the item as an instrument
fault, never as the known break (:func:`observed_stopped`).

Bed venue only (``tests/conformance/_venue.py``, ``BED_ONLY_MODULES``): the
hermetic venue has no docker parent.
"""

import dataclasses

import pytest

from otto.host.session import ShellSession
from tests._fixtures import witness_shell
from tests._fixtures.session_stop import old_mark_only
from tests.conformance._answer import assert_own_answer, follow_up
from tests.conformance._container_cells import BED_CONTAINER
from tests.conformance._entry import issue, opened
from tests.conformance._known_failure import KnownFailure
from tests.conformance._options import fresh_token
from tests.conformance._parts import Parts, PartsFailed, parts_failed
from tests.conformance._resolved import ResolvedCell
from tests.conformance._sample import cell_label
from tests.conformance._sinks import KnownLeak
from tests.conformance._witness import Witness, finished_reads_stopped, witness
from tests.conformance.test_cancel_contract import (
    _STOPPED_WITHIN_S,
    _cancel_once_started,
    _seen_stopped,
    cancel_stimulus,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.conformance]

CONTAINER_CELLS = True

TIMED_OUT, CANCELLED, FOLLOW_UP = "timed-out", "cancelled", "follow-up"
"""The item's parts."""

_BUDGET_S = 1.0
"""The timed-out call's budget: well inside the witnessed command's own life."""

_NEITHER = "neither"
"""What a broken observer answers: no state the witness knows."""

_ITEM = "test_a_stopped_container_exec_leaves_no_command_running"


def applicable_cell(resolved: ResolvedCell) -> bool:
    """The container cells."""
    return resolved.kind == BED_CONTAINER


def asked_parts(resolved: ResolvedCell, test_name: str) -> "list[str]":
    """Every part *test_name* asks on *resolved*."""
    return [TIMED_OUT, CANCELLED, FOLLOW_UP]


def expected_item_failure(resolved: ResolvedCell, test_name: str) -> "KnownFailure | None":
    """On every container cell the parent's stop leaves the command inside running."""
    if test_name != _ITEM:
        return None
    return KnownFailure(
        reason=(
            "a timed-out or cancelled container exec leaves its command running "
            "in the container (#1200)"
        ),
        raises=parts_failed(TIMED_OUT, CANCELLED),
    )


def expected_frame_leak(resolved: ResolvedCell, test_name: str) -> "KnownLeak | None":
    """No item here is known to leak otto's frame."""
    return None


async def observed_stopped(w: Witness, resolved: ResolvedCell) -> bool:
    """Whether *w* reads stopped within the bound; a fault of the witness raises, as itself.

    Outside any part: :meth:`Witness.state` raises an ``AssertionError`` for a
    witness never written or an observation that failed, which a part would
    take for the break it judges.
    """
    return await _seen_stopped(w, resolved.vocabulary)


def judge_stopped(stopped: bool, parts: Parts, part: str, label: str) -> None:
    """The part *part* holds when the witness read the stopped command stopped."""
    with parts.bounded(part):
        assert stopped, (
            f"{label}: the {part} command still runs in the container "
            f"{_STOPPED_WITHIN_S}s after the call returned"
        )


async def timed_out_and_observed(host, resolved: ResolvedCell, w: Witness) -> bool:
    """Time the witnessed command out, then whether the witness reads it stopped."""
    got = await issue(host, resolved, cancel_stimulus(resolved, w.path), timeout=_BUDGET_S)
    assert got.timed_out, f"{cell_label(resolved)}: the witnessed command did not time out"
    return await observed_stopped(w, resolved)


async def cancelled_and_observed(host, resolved: ResolvedCell, w: Witness) -> bool:
    """Cancel the witnessed command once it started, then whether the witness reads it stopped."""
    await _cancel_once_started(host, resolved, cancel_stimulus(resolved, w.path))
    return await observed_stopped(w, resolved)


@pytest.mark.entries("exec")
@pytest.mark.observable(
    "after a witnessed `{words.long_running_command}` in the container is timed out, and "
    "after another is cancelled once it started: whether the process each recorded is read "
    "as stopped inside the container within the bound otto's stop waits, and whether "
    "`printf` of a fresh token then answers exactly it with exit 0"
)
async def test_a_stopped_container_exec_leaves_no_command_running(
    resolved_cell: ResolvedCell,
) -> None:
    """Timed out, then cancelled: each command gone; then the container answers."""
    label = cell_label(resolved_cell)
    parts = Parts(label, asked_parts(resolved_cell, _ITEM))
    async with opened(resolved_cell) as host:
        async with witness(resolved_cell, host, purpose="timeout") as w:
            stopped = await timed_out_and_observed(host, resolved_cell, w)
        judge_stopped(stopped, parts, TIMED_OUT, label)
        async with witness(resolved_cell, host, purpose="cancel") as w:
            stopped = await cancelled_and_observed(host, resolved_cell, w)
        judge_stopped(stopped, parts, CANCELLED, label)
        with parts.bounded(FOLLOW_UP):
            case = follow_up(resolved_cell, fresh_token())
            got = await issue(host, resolved_cell, case.command)
            assert_own_answer(got, resolved=resolved_cell, case=case, label=label)
    parts.finish()


def _faulty(w: Witness, answer: str) -> Witness:
    """*w*, read by an observer that answers *answer* whatever the process does."""

    async def observe() -> str:
        return answer

    return dataclasses.replace(w, _observe=observe)


async def _instrument_fault(w: Witness, resolved: ResolvedCell, label: str) -> str:
    """The fault *w* raises when observed, as the item observes it; fails when read as a state.

    The fault is a plain ``AssertionError`` raised outside every part, so the
    item's expected failure, bounded to its parts' class, never absorbs it.
    """
    try:
        stopped = await observed_stopped(w, resolved)
    except PartsFailed:
        raise
    except AssertionError as fault:
        return str(fault)
    state = "stopped" if stopped else "running"
    raise AssertionError(f"{label}: a faulty witness was read as {state}")


# ==========================================================================
# POSITIVE CONTROL -- proof that this observable CAN GO RED on this cell
# ==========================================================================


@pytest.mark.entries("exec")
@pytest.mark.positive_control("failure-container-stop")
async def test_control_with_the_stop_disabled_the_command_is_seen_running(
    resolved_cell: ResolvedCell,
) -> None:
    """With the parent's stop disabled, a timed-out and a cancelled command read as running.

    A container delegates its stop to its parent's session, so the seam is
    the parent's ``ShellSession._stop_interrupted_command``, replaced by the
    arm that only marks the session; the control proves the replacement was
    called for each, on the pooled session the ``exec`` disposes of, and that
    each call was really timed out or cancelled.

    Then the observer, both ways: a process that exited must read stopped,
    so an observer that reads every process running fails here (the unit
    harness drives that observer, ``tests/unit/test_support_matrix.py``); an
    observer that reads every process stopped would read the disabled stop's
    command stopped, which the check above refuses. A witness nothing wrote,
    and an observer that answers neither state, each raise as a fault of the
    witness, never read as a stopped or a running command.

    WHILE THE BREAK IS OPEN, the contract and this control both read the
    command running, so this control shows that the check can go red and that
    the observer tells running from stopped inside the container. It cannot
    show the contract's ``stopped`` part passing on a container, since no
    container's stop works yet.
    """
    label = cell_label(resolved_cell)
    called: "list[bool]" = []

    async def marks_only(self, *, restore, disposable=False) -> None:
        called.append(disposable)
        await old_mark_only(self, restore=restore, disposable=disposable)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(ShellSession, "_stop_interrupted_command", marks_only)
        async with opened(resolved_cell) as host:
            async with witness(resolved_cell, host, purpose="timeout") as w:
                timed_out = await timed_out_and_observed(host, resolved_cell, w)
            assert len(called) == 1, f"{label}: the disabled stop ran {len(called)} times"
            assert await observed_stopped(_faulty(w, witness_shell.STOPPED), resolved_cell), (
                f"{label}: an observer that reads every process stopped was not read so"
            )
            async with witness(resolved_cell, host, purpose="cancel") as w:
                cancelled = await cancelled_and_observed(host, resolved_cell, w)
            assert called == [True, True], (
                f"{label}: the disabled stop ran {len(called)} times, disposable {called}"
            )
            assert not timed_out, f"{label}: with the stop disabled a timed-out command stopped"
            assert not cancelled, f"{label}: with the stop disabled a cancelled command stopped"
            async with witness(resolved_cell, host, purpose="finished") as done:
                assert await finished_reads_stopped(resolved_cell, host, done), (
                    f"{label}: a process that exited reads as running"
                )
            async with witness(resolved_cell, host, purpose="unwritten") as w:
                missing = await _instrument_fault(w, resolved_cell, label)
                unread = _faulty(w, _NEITHER)
                failed = await _instrument_fault(unread, resolved_cell, label)
    assert missing.startswith("no start witness"), missing
    assert failed.startswith("observation failed"), failed
