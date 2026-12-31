"""A command's answer is its own on a shell already tracing when otto gets it.

The trace is turned on by the session-setup hook
(:func:`~tests.conformance._answer.traced_opener`), so every session the
host sets up traces from its start, the named one too. Only a cell whose
venue offers a hooked opener (``open_shell_host``) can be asked: every such
cell on the hermetic venue, one per host and term on the bed. Each entry
that keeps shell state is an item, landed through the hook
(``@pytest.mark.landings("hooked")``): four follow-ups are issued and judged together, as
on the prior-trace surface (``test_answer_traced_contract.py``), whose
docstring says how the body's and the teardown's expectations stand apart.
"""

import dataclasses
from collections.abc import Sequence

import pytest

from tests.conformance._answer import (
    CALLS,
    LEAK_PLACES,
    answer_domain,
    ask_follow_ups,
    assert_each_fault_fails_its_own_part,
    calls_on,
    in_answer_domain,
    judge_traced,
    judged_parts,
    lines_of,
    offers_the_form,
    traced_case,
    traced_opener,
    traced_parts,
)
from tests.conformance._framing import clean
from tests.conformance._known_failure import TRACED_AT_OPEN_ISSUE, KnownFailure
from tests.conformance._mints import ids_since, mint_mark
from tests.conformance._options import fresh_token
from tests.conformance._parts import Parts
from tests.conformance._path_domain import EVERY, Known, known_item_failure
from tests.conformance._resolved import ResolvedCell
from tests.conformance._sample import cell_label
from tests.conformance._sinks import KnownLeak
from tests.conformance._venue import HERMETIC

pytestmark = [pytest.mark.asyncio, pytest.mark.conformance]

_ITEM = "test_a_shell_traced_at_open_leaves_each_answer_its_own"

_KNOWN: "dict[tuple[str, str], Known | None]" = {
    (_ITEM, EVERY): Known(
        issue=f"#{TRACED_AT_OPEN_ISSUE}",
        what=(
            "on a shell traced from its setup every other call reads as never run and its "
            "answer arrives with the next call"
        ),
        parts=traced_parts,
    )
}


def takes_the_hook(resolved: ResolvedCell) -> bool:
    """Whether *resolved*'s venue can open its host with a session hook."""
    return resolved.open_shell_host is not None


def applies(resolved: ResolvedCell) -> bool:
    """A shell that can trace its commands, on a host the venue can open with a session hook,
    by an entry the host offers (:func:`offers_the_form`)."""
    return (
        resolved.vocabulary.trace_on_command is not None
        and takes_the_hook(resolved)
        and offers_the_form(resolved)
    )


def drawn(space: "Sequence[ResolvedCell]", venue: str) -> "frozenset[str]":
    """The answer contracts' draw; hermetically, only the cells a hook can open.

    Few of the hermetic cells have one, and a sample of the rest would leave the item none.
    """
    hooked = [cell for cell in space if takes_the_hook(cell)]
    return answer_domain(hooked if venue == HERMETIC else space, venue)


def applicable_cell(resolved: ResolvedCell) -> bool:
    """A cell of the answer domain whose shell can be traced from its setup (:func:`applies`)."""
    return in_answer_domain(resolved, drawn) and applies(resolved)


def asked_parts(resolved: ResolvedCell, test_name: str) -> "list[str]":
    """Every part *test_name* asks on *resolved*."""
    return judged_parts(resolved.entry)


def expected_item_failure(resolved: ResolvedCell, test_name: str) -> "KnownFailure | None":
    """The item fails its form's codes and answers on every cell."""
    return known_item_failure(_KNOWN, resolved, test_name)


def expected_frame_leak(resolved: ResolvedCell, test_name: str) -> "KnownLeak | None":
    """Every item here opens a traced shell, the control too, and leaks BEGIN and READY."""
    return KnownLeak(
        reason=(
            "otto's frame leaks to the logs under a shell traced from its setup "
            f"(#{TRACED_AT_OPEN_ISSUE})"
        ),
        places=LEAK_PLACES,
        text=r"_(BEGIN|READY)__",
    )


# --------------------------------------------------------------------------
# answer-traced-at-open
# --------------------------------------------------------------------------


@pytest.mark.entries("run", "session")
@pytest.mark.landings("hooked")
@pytest.mark.observable(
    "on the entry's shell, traced from its setup, four calls each completing "
    "with its own exit code and its own answer as a line of its value, and no marker of otto's "
    "frame in any value; the trace lines are not judged"
)
async def test_a_shell_traced_at_open_leaves_each_answer_its_own(
    resolved_cell: ResolvedCell,
) -> None:
    """Four calls on a shell the hook traced, judged together in the form's parts."""
    label = cell_label(resolved_cell)
    parts = Parts(label, asked_parts(resolved_cell, _ITEM))
    async with (
        traced_opener(resolved_cell)() as host,
        calls_on(host, resolved_cell.entry) as call,
    ):
        calls = await ask_follow_ups(call, resolved_cell, CALLS)
    judge_traced(calls, resolved=resolved_cell, form=resolved_cell.entry, parts=parts, label=label)
    parts.finish()


@pytest.mark.entries("run", "session")
@pytest.mark.landings("hooked")
@pytest.mark.positive_control("answer-traced-at-open")
async def test_control_a_shell_traced_through_the_hook_is_seen(
    resolved_cell: ResolvedCell,
) -> None:
    """The hook really traces the entry's shell, and the judge refuses each planted fault.

    The shell's option letters must hold ``x``, so a red item is the
    product's and not the plant's. The faults are planted in values made honest, since the
    known break spoils the shell's own (:func:`assert_each_fault_fails_its_own_part`).
    """
    label = cell_label(resolved_cell)
    flags_command = resolved_cell.vocabulary.shell_flags_command
    assert flags_command is not None
    mark = mint_mark()
    async with (
        traced_opener(resolved_cell)() as host,
        calls_on(host, resolved_cell.entry) as call,
    ):
        flags = clean(await call(flags_command), resolved_cell, flags_command)
        [(case, got)] = await ask_follow_ups(call, resolved_cell, 1)
    clean(got, resolved_cell, case.command)
    assert any(line and "+" not in line and "x" in line for line in lines_of(flags.output)), (
        f"{label}: the hooked shell's options read {flags.output!r}, with no `x`: "
        f"the hook did not trace it"
    )
    honest = [
        (one, dataclasses.replace(got, output=one.value, retcode=one.retcode))
        for one in (case, traced_case(resolved_cell, fresh_token(), 1))
    ]
    assert_each_fault_fails_its_own_part(honest, resolved_cell, label, ids_since(mark))
