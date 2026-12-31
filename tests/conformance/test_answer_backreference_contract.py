"""A command's answer is its own when ``expects`` holds a numbered backreference.

``run`` and ``exec`` are an item each. A command prints ``aa``, reads a line,
then reads again for a few seconds;
``expects`` answers ``(a)\\1``. Its parts: ``<form>-compiles``, the call
takes the pattern (only the measured composition error is read as a
failure, :func:`~tests.conformance._answer.composition_refused`);
``<form>-answered-once``, judged only when the call returned, the first read
got the answer and the second nothing; and ``<form>-follow-up``, the next
call's own answer. The test's own patterns are compiled at import, outside
every part.

The domain is every cell on the hermetic venue and one per host and term
on the bed, of a shell with a command that reads.
"""

import dataclasses
import re
from functools import partial

import pytest

from tests.conformance._answer import (
    answer_domain,
    assert_answered_once,
    assert_own_answer,
    calls_on,
    composition_refused,
    follow_up,
    in_answer_domain,
)
from tests.conformance._entry import opened
from tests.conformance._framing import clean
from tests.conformance._known_failure import BACKREFERENCE_ISSUE, KnownFailure
from tests.conformance._options import fresh_token
from tests.conformance._parts import Parts, assert_refused_because
from tests.conformance._path_domain import EVERY, Known, known_item_failure
from tests.conformance._resolved import ResolvedCell
from tests.conformance._sample import cell_label

pytestmark = [pytest.mark.asyncio, pytest.mark.conformance]

BACKREFERENCE = re.compile(r"(a)\1").pattern
"""The pattern with a numbered backreference; compiled here, so it is known to compile."""

NO_BACKREFERENCE = re.compile(r"(a)a").pattern
"""The control's pattern: the same match, no backreference."""

CALL_S = 20.0
"""The budget of one call: the second read gives up after 3 s."""


def _answer_word() -> str:
    """A fresh answer no pattern here matches: upper case, so it never holds ``aa``.

    A lower-case token holding ``aa`` was measured re-matching the pattern in
    the ``r1:`` line the answer causes, so the read was answered twice.
    """
    return fresh_token().upper()


_ITEM = "test_a_backreference_in_expects_compiles_and_answers_once"

_KNOWN: "dict[tuple[str, str], Known | None]" = {
    (_ITEM, EVERY): Known(
        issue=f"#{BACKREFERENCE_ISSUE}",
        what="otto's composed expects pattern refuses a numbered backreference",
        parts=lambda resolved: (f"{resolved.entry}-compiles",),
    )
}


def applies(resolved: ResolvedCell) -> bool:
    """A shell with a command that reads (POSIX)."""
    return resolved.vocabulary.expects_read_twice_command is not None


drawn = answer_domain
"""The cells the draw keeps of a space, of those :func:`applies` takes."""


def applicable_cell(resolved: ResolvedCell) -> bool:
    """A cell of the answer domain whose shell has a command that reads (:func:`applies`)."""
    return in_answer_domain(resolved) and applies(resolved)


def asked_parts(resolved: ResolvedCell, test_name: str) -> "list[str]":
    """Every part *test_name* asks on *resolved*."""
    return [f"{resolved.entry}-{kind}" for kind in ("compiles", "answered-once", "follow-up")]


def expected_item_failure(resolved: ResolvedCell, test_name: str) -> "KnownFailure | None":
    """otto's composed pattern breaks the numbered group on each form."""
    return known_item_failure(_KNOWN, resolved, test_name)


# --------------------------------------------------------------------------
# answer-backreference
# --------------------------------------------------------------------------


@pytest.mark.entries("run", "exec")
@pytest.mark.observable(
    "whether expects with `(a)\\1` against `aa` is taken, answers the first "
    "read only, and leaves the next call its own answer"
)
async def test_a_backreference_in_expects_compiles_and_answers_once(
    resolved_cell: ResolvedCell,
) -> None:
    """The pattern is taken, answered once, and the next call is its own."""
    label = cell_label(resolved_cell)
    command = resolved_cell.vocabulary.expects_read_twice_command
    assert command is not None
    parts = Parts(label, asked_parts(resolved_cell, _ITEM))
    form = resolved_cell.entry
    async with opened(resolved_cell) as host, calls_on(host, form) as call:
        answer = _answer_word()
        got = None
        with parts.bounded(f"{form}-compiles"), composition_refused():
            got = await call(command, expects=[(BACKREFERENCE, f"{answer}\n")], timeout=CALL_S)
        if got is None:
            parts.leave(f"{form}-answered-once", after=[f"{form}-compiles"])
        else:
            with parts.bounded(f"{form}-answered-once"):
                clean(got, resolved_cell, command)
                assert_answered_once(got, answer=answer, command=command, label=label)
        case = follow_up(resolved_cell, fresh_token())
        after = await call(case.command)
        with parts.bounded(f"{form}-follow-up"):
            assert_own_answer(after, resolved=resolved_cell, case=case, label=label)
    parts.finish()


@pytest.mark.entries("run", "exec")
@pytest.mark.positive_control("answer-backreference")
async def test_control_an_answer_sent_twice_is_refused(resolved_cell: ResolvedCell) -> None:
    """The once judge passes one answer and refuses a second one, and none.

    Without a backreference, a command that offers ``aa`` once is answered
    once and must pass; one that offers it twice is answered at each offer,
    and the judge must refuse it; so it must a value with no answer, one with no second read, and
    a call that ran out of time.
    Each call completes within its budget.
    """
    label = cell_label(resolved_cell)
    words = resolved_cell.vocabulary
    once = words.expects_read_twice_command
    twice = words.expects_offered_twice_command
    assert once is not None
    assert twice is not None
    answer = _answer_word()
    expects = [(NO_BACKREFERENCE, f"{answer}\n")]
    async with opened(resolved_cell) as host, calls_on(host, resolved_cell.entry) as call:
        single = clean(await call(once, expects=expects, timeout=CALL_S), resolved_cell, once)
        double = clean(await call(twice, expects=expects, timeout=CALL_S), resolved_cell, twice)
    for got, command in ((single, once), (double, twice)):
        assert not got.timed_out, f"{label}: `{command}` did not complete in {CALL_S} s"
    assert_answered_once(single, answer=answer, command=once, label=label)
    assert f"r1:{answer}" in double.output, f"{label}: `{twice}` read {double.output!r} at first"
    judge = partial(assert_answered_once, answer=answer, label=label)
    await assert_refused_because(partial(judge, double, command=twice), "was answered twice", label)
    faults = [
        ("at first", dataclasses.replace(single, output=single.output.replace(answer, ""))),
        ("empty second read", dataclasses.replace(single, output=f"r1:{answer}")),
        ("did not complete", dataclasses.replace(single, timed_out=True)),
    ]
    for because, planted in faults:
        await assert_refused_because(partial(judge, planted, command=once), because, label)
