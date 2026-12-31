"""A command's answer is its own on a shell already tracing when otto gets it.

The trace is turned on by the session-setup hook
(:func:`~tests.conformance._answer.traced_opener`), so every session the
host sets up traces from its start, the named one too. Only a cell whose
venue offers a hooked opener (``open_shell_host``) can be asked: every such
cell on the hermetic venue, one per host and term on the bed. Per form
that keeps shell state, four follow-ups are issued and judged together, as
on the prior-trace surface (``test_answer_traced_contract.py``), whose
docstring says how the body's and the teardown's expectations stand apart.
"""

import dataclasses

import pytest

from tests.conformance._answer import (
    CALLS,
    LEAK_PLACES,
    answer_domain,
    ask_follow_ups,
    assert_answers,
    assert_codes,
    calls_on,
    forms_of,
    in_answer_domain,
    judge_traced,
    lines_of,
    traced_case,
    traced_opener,
    traced_parts,
)
from tests.conformance._entry import RUN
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

_ITEM = "test_a_shell_traced_at_open_leaves_each_answer_its_own"

_KNOWN: "dict[tuple[str, str], Known | None]" = {
    (_ITEM, EVERY): Known(
        issue="#1986",
        what=(
            "on a shell traced from its setup every other call reads as never run and its "
            "answer arrives with the next call"
        ),
        parts=traced_parts,
    )
}


def applies(resolved: ResolvedCell) -> bool:
    """A shell that can trace its commands, on a host the venue can open with a session hook."""
    return resolved.vocabulary.trace_on_command is not None and resolved.open_shell_host is not None


drawn = answer_domain
"""The cells the draw keeps of a space, of those :func:`applies` takes."""


def applicable_cell(resolved: ResolvedCell) -> bool:
    """A cell of the answer domain whose shell can be traced from its setup (:func:`applies`)."""
    return in_answer_domain(resolved) and applies(resolved)


def expected_item_failure(resolved: ResolvedCell, test_name: str) -> "KnownFailure | None":
    """The item fails every form's codes and answers on every cell."""
    return known_item_failure(_KNOWN, resolved, test_name)


def expected_frame_leak(resolved: ResolvedCell, test_name: str) -> "KnownLeak | None":
    """Every item here opens a traced shell, the control too, and leaks BEGIN and READY."""
    return KnownLeak(
        reason="otto's frame leaks to the logs under a shell traced from its setup (#1986)",
        places=LEAK_PLACES,
        text=r"_(BEGIN|READY)__",
    )


# --------------------------------------------------------------------------
# answer-traced-at-open
# --------------------------------------------------------------------------


@pytest.mark.observable(
    "on a shell traced from its setup, on run and a named session, four calls each completing "
    "with its own exit code and its own answer as a line of its value, and no marker of otto's "
    "frame in any value; the trace lines are not judged"
)
async def test_a_shell_traced_at_open_leaves_each_answer_its_own(
    resolved_cell: ResolvedCell,
) -> None:
    """Four calls per form on a shell the hook traced, judged together in each form's parts."""
    label = cell_label(resolved_cell)
    parts = Parts(label)
    async with traced_opener(resolved_cell)() as host:
        for form in forms_of(resolved_cell, stateful=True):
            async with calls_on(host, form) as call:
                calls = await ask_follow_ups(call, resolved_cell, CALLS)
            judge_traced(calls, resolved=resolved_cell, form=form, parts=parts, label=label)
    parts.finish()


@pytest.mark.positive_control("answer-traced-at-open")
async def test_control_a_shell_traced_through_the_hook_is_seen(
    resolved_cell: ResolvedCell,
) -> None:
    """The hook really traces this cell's shell, and the judges refuse what they must.

    The shell's option letters must hold ``x``, so a red item is the
    product's and not the plant's. A value made to exit otherwise, a value
    judged as another call's, and a value with a minted BEGIN line spliced
    in must each be refused.
    """
    label = cell_label(resolved_cell)
    words = resolved_cell.vocabulary
    flags_command = words.shell_flags_command
    assert flags_command is not None
    mark = mint_mark()
    async with traced_opener(resolved_cell)() as host, calls_on(host, RUN) as call:
        flags = clean(await call(flags_command), resolved_cell, flags_command)
        [(case, got)] = await ask_follow_ups(call, resolved_cell, 1)
    clean(got, resolved_cell, case.command)
    assert any(line and "+" not in line and "x" in line for line in lines_of(flags.output)), (
        f"{label}: the hooked shell's options read {flags.output!r}, with no `x`: "
        f"the hook did not trace it"
    )
    exited_otherwise = dataclasses.replace(got, retcode=case.retcode + 1)
    assert await refuses(lambda: assert_codes([(case, exited_otherwise)], label))
    other = traced_case(resolved_cell, fresh_token(), 1)
    answered = dataclasses.replace(got, output=case.value)
    assert await refuses(lambda: assert_answers([(other, answered)], label))
    assert_a_spliced_marker_is_refused(answered, case.command, resolved_cell, ids_since(mark))
