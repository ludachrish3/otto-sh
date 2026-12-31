"""A command's answer is its own on a shell the caller set to trace each command (``set -x``).

The domain is every cell on the hermetic venue and one per host and term
on the bed, of the cells whose shell can trace. Per form that keeps shell
state (``run`` and a named session, :func:`~tests.conformance._answer.forms_of`),
the trace is turned on, then
four calls are issued, each whatever the earlier ones gave, each printing
its own answer and exiting with a code no neighbour has. They are judged
together in parts per form: every call completed, every exit code exact,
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
    assert_answers,
    assert_codes,
    assert_frame_free,
    calls_on,
    forms_of,
    in_answer_domain,
    judge_traced,
    traced_case,
    traced_parts,
)
from tests.conformance._entry import RUN, opened
from tests.conformance._frame_stimuli import assert_a_spliced_marker_is_refused
from tests.conformance._framing import clean
from tests.conformance._halves import refuses
from tests.conformance._known_failure import KnownFailure
from tests.conformance._mints import ids_since, mint_mark
from tests.conformance._options import fresh_token
from tests.conformance._parts import Parts
from tests.conformance._path_domain import EVERY, Known, known_item_failure
from tests.conformance._resolved import ResolvedCell
from tests.conformance._sample import cell_label
from tests.conformance._sinks import KnownLeak

pytestmark = [pytest.mark.asyncio, pytest.mark.conformance]

_ITEM = "test_a_prior_set_x_leaves_each_answer_its_own"

_KNOWN: "dict[tuple[str, str], Known | None]" = {
    (_ITEM, EVERY): Known(
        issue="#1906",
        what=(
            "after `set -x` every other call reads as never run and each answer arrives one "
            "call late or more, the lag growing"
        ),
        parts=traced_parts,
    )
}


def applies(resolved: ResolvedCell) -> bool:
    """A shell that can trace its commands (``trace_on_command``)."""
    return resolved.vocabulary.trace_on_command is not None


drawn = answer_domain
"""The cells the draw keeps of a space, of those :func:`applies` takes."""


def applicable_cell(resolved: ResolvedCell) -> bool:
    """A cell of the answer domain whose shell can trace (:func:`applies`)."""
    return in_answer_domain(resolved) and applies(resolved)


def expected_item_failure(resolved: ResolvedCell, test_name: str) -> "KnownFailure | None":
    """The traced item fails every form's codes and answers on every cell."""
    return known_item_failure(_KNOWN, resolved, test_name)


def expected_frame_leak(resolved: ResolvedCell, test_name: str) -> "KnownLeak | None":
    """The traced item leaks the BEGIN marker to the logs; the control traces nothing."""
    if test_name != _ITEM:
        return None
    return KnownLeak(
        reason="otto's frame leaks to the logs under a traced shell (#1906)",
        places=LEAK_PLACES,
        text=r"_BEGIN__",
    )


# --------------------------------------------------------------------------
# answer-traced-prior
# --------------------------------------------------------------------------


@pytest.mark.observable(
    "after `set -x` on run and a named session, four calls each completing with its own exit "
    "code and its own answer as a line of its value, and no marker of otto's frame in any "
    "value; the trace lines are not judged"
)
async def test_a_prior_set_x_leaves_each_answer_its_own(resolved_cell: ResolvedCell) -> None:
    """Four calls per form after the trace is on, judged together in each form's parts."""
    label = cell_label(resolved_cell)
    trace = resolved_cell.vocabulary.trace_on_command
    assert trace is not None
    parts = Parts(label)
    async with opened(resolved_cell) as host:
        for form in forms_of(resolved_cell, stateful=True):
            async with calls_on(host, form) as call:
                turned = await call(trace)
                with parts.part(SETUP):
                    clean(turned, resolved_cell, trace)
                    assert turned.retcode == 0, f"{label}: `{trace}` exited {turned.retcode}"
                calls = await ask_follow_ups(call, resolved_cell, CALLS)
            judge_traced(calls, resolved=resolved_cell, form=form, parts=parts, label=label)
    parts.finish()


@pytest.mark.positive_control("answer-traced-prior")
async def test_control_a_wrong_code_a_missing_token_or_a_frame_line_is_refused(
    resolved_cell: ResolvedCell,
) -> None:
    """On an untraced shell each traced judge passes honest calls and refuses a planted fault.

    The failing command judged as a follow-up must be refused by the code
    judge; a follow-up judged as another's must be refused by the answer
    judge; a value with a minted BEGIN line spliced in must be refused by
    the frame check.
    """
    label = cell_label(resolved_cell)
    words = resolved_cell.vocabulary
    mark = mint_mark()
    async with opened(resolved_cell) as host, calls_on(host, RUN) as call:
        honest = await ask_follow_ups(call, resolved_cell, 2)
        failed = clean(await call(words.failing_command), resolved_cell, words.failing_command)
    assert_codes(honest, label)
    assert_answers(honest, label)
    assert_frame_free(honest, resolved_cell)
    (first, first_got), (_, second_got) = honest
    assert await refuses(lambda: assert_codes([(first, failed)], label)), (
        f"{label}: the code judge took exit {failed.retcode} for {first.retcode}"
    )
    assert await refuses(lambda: assert_answers([(first, second_got)], label)), (
        f"{label}: the answer judge took the second call's value as the first's"
    )
    late = traced_case(resolved_cell, fresh_token(), 2)
    assert await refuses(lambda: assert_answers([(late, first_got), (first, second_got)], label))
    assert_a_spliced_marker_is_refused(first_got, first.command, resolved_cell, ids_since(mark))
