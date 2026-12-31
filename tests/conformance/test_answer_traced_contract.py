"""A command's answer is its own on a shell the caller set to trace each command (``set -x``).

The domain is every cell on the hermetic venue and one per host and term
on the bed, of the cells whose shell can trace. Each entry that keeps shell
state (``run`` and a named session) is an item: the trace is turned on, then
four calls are issued, each whatever the earlier ones gave, each printing
its own answer and exiting with a code no neighbour has. They are judged
together in parts: every call completed, every exit code exact,
each call's own answer a line of its value with no other call's answer in
it, and no marker of otto's frame in any value. The trace lines are not
judged: their place in the value is not ruled.

A known break carries two expectations, judged apart: the body's strict
expected failure (its exact failed parts) and the teardown's expected
frame leak in the logs (:func:`expected_frame_leak`). Pytest reports each
as an expected failure, neither absorbs a change in the other, the
observation record carries the body's reason, and the cell reads as
measured broken.
"""

import pytest

from tests.conformance._answer import (
    CALLS,
    LEAK_PLACES,
    SETUP,
    answer_domain,
    ask_follow_ups,
    assert_each_fault_fails_its_own_part,
    calls_on,
    in_answer_domain,
    judge_traced,
    judged_parts,
    offers_the_form,
    traced_parts,
)
from tests.conformance._entry import opened
from tests.conformance._framing import clean
from tests.conformance._known_failure import TRACED_PRIOR_ISSUE, KnownFailure
from tests.conformance._mints import ids_since, mint_mark
from tests.conformance._parts import Parts
from tests.conformance._path_domain import EVERY, Known, known_item_failure
from tests.conformance._resolved import ResolvedCell
from tests.conformance._sample import cell_label
from tests.conformance._sinks import KnownLeak

pytestmark = [pytest.mark.asyncio, pytest.mark.conformance]

_ITEM = "test_a_prior_set_x_leaves_each_answer_its_own"

_KNOWN: "dict[tuple[str, str], Known | None]" = {
    (_ITEM, EVERY): Known(
        issue=f"#{TRACED_PRIOR_ISSUE}",
        what=(
            "after `set -x` every other call reads as never run and each answer arrives one "
            "call late or more, the lag growing"
        ),
        parts=traced_parts,
    )
}


def applies(resolved: ResolvedCell) -> bool:
    """A shell that can trace its commands (``trace_on_command``), by an entry its host offers
    (:func:`offers_the_form`)."""
    return resolved.vocabulary.trace_on_command is not None and offers_the_form(resolved)


drawn = answer_domain
"""The cells the draw keeps of a space, of those :func:`applies` takes."""


def applicable_cell(resolved: ResolvedCell) -> bool:
    """A cell of the answer domain whose shell can trace (:func:`applies`)."""
    return in_answer_domain(resolved) and applies(resolved)


def asked_parts(resolved: ResolvedCell, test_name: str) -> "list[str]":
    """Every part *test_name* asks on *resolved*."""
    return [SETUP, *judged_parts(resolved.entry)]


def expected_item_failure(resolved: ResolvedCell, test_name: str) -> "KnownFailure | None":
    """The traced item fails its form's codes and answers on every cell."""
    return known_item_failure(_KNOWN, resolved, test_name)


def expected_frame_leak(resolved: ResolvedCell, test_name: str) -> "KnownLeak | None":
    """The traced item leaks the BEGIN marker to the logs; the control traces nothing."""
    if test_name != _ITEM:
        return None
    return KnownLeak(
        reason=f"otto's frame leaks to the logs under a traced shell (#{TRACED_PRIOR_ISSUE})",
        places=LEAK_PLACES,
        text=r"_BEGIN__",
    )


# --------------------------------------------------------------------------
# answer-traced-prior
# --------------------------------------------------------------------------


@pytest.mark.entries("run", "session")
@pytest.mark.observable(
    "after `set -x` on the entry's shell, four calls each completing with its own exit "
    "code and its own answer as a line of its value, and no marker of otto's frame in any "
    "value; the trace lines are not judged"
)
async def test_a_prior_set_x_leaves_each_answer_its_own(resolved_cell: ResolvedCell) -> None:
    """Four calls after the trace is on, judged together in the form's parts."""
    label = cell_label(resolved_cell)
    trace = resolved_cell.vocabulary.trace_on_command
    assert trace is not None
    parts = Parts(label, asked_parts(resolved_cell, _ITEM))
    async with opened(resolved_cell) as host, calls_on(host, resolved_cell.entry) as call:
        turned = await call(trace)
        with parts.bounded(SETUP):
            clean(turned, resolved_cell, trace)
            assert turned.retcode == 0, f"{label}: `{trace}` exited {turned.retcode}"
        calls = await ask_follow_ups(call, resolved_cell, CALLS)
    judge_traced(calls, resolved=resolved_cell, form=resolved_cell.entry, parts=parts, label=label)
    parts.finish()


@pytest.mark.entries("run", "session")
@pytest.mark.positive_control("answer-traced-prior")
async def test_control_a_wrong_code_a_missing_token_or_a_frame_line_is_refused(
    resolved_cell: ResolvedCell,
) -> None:
    """On an untraced shell the traced judge passes honest calls and refuses each planted fault.

    Each fault is refused in the part that is about it
    (:func:`assert_each_fault_fails_its_own_part`).
    """
    label = cell_label(resolved_cell)
    mark = mint_mark()
    async with opened(resolved_cell) as host, calls_on(host, resolved_cell.entry) as call:
        honest = await ask_follow_ups(call, resolved_cell, 2)
    assert_each_fault_fails_its_own_part(honest, resolved_cell, label, ids_since(mark))
