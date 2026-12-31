"""A command's answer is its own: a follow-up call returns its own answer and nothing else.

Each form a cell runs (:func:`~tests.conformance._answer.forms_of`: ``run``,
``exec`` and a named session) is asked two follow-up calls, each the
vocabulary's distinct answer with a token new to the call: a ``printf`` on a
POSIX shell, and on a Zephyr shell an unknown command the shell quotes back
with its own status. Each value must be exactly its own answer and each exit
code the command's, so an answer left on the line, or taken by the wrong
call, fails the form's part. On a cell with an application shell
(``tests/conformance/test_frame_app_shell_contract.py``), two ``cmd`` calls
of the shell's own distinct statement are judged by their value alone.

The domain is every cell on the hermetic venue and one cell per host and
term on the bed (:func:`~tests.conformance._answer.in_answer_domain`).
"""

import pytest

from tests.conformance import test_frame_app_shell_contract as _app_shell
from tests.conformance._answer import (
    answer_domain,
    assert_own_answer,
    calls_on,
    follow_up,
    forms_of,
    in_answer_domain,
)
from tests.conformance._entry import RUN, opened
from tests.conformance._framing import clean
from tests.conformance._halves import refuses
from tests.conformance._known_failure import KnownFailure
from tests.conformance._options import fresh_token
from tests.conformance._parts import Parts
from tests.conformance._resolved import ResolvedCell
from tests.conformance._sample import cell_label
from tests.conformance._sinks import KnownLeak

pytestmark = [pytest.mark.asyncio, pytest.mark.conformance]

APP_SHELL = "app-shell"
"""The part of the follow-up item asked through an application shell's ``cmd``."""


def applies(resolved: ResolvedCell) -> bool:
    """Every cell: each runs commands."""
    return True


drawn = answer_domain
"""The cells the draw keeps of a space, of those :func:`applies` takes."""


def applicable_cell(resolved: ResolvedCell) -> bool:
    """A cell of the answer domain (:func:`in_answer_domain`)."""
    return applies(resolved) and in_answer_domain(resolved)


def expected_item_failure(resolved: ResolvedCell, test_name: str) -> "KnownFailure | None":
    """No item here has a known break: the follow-up was measured clean on every cell."""
    return None


def expected_frame_leak(resolved: ResolvedCell, test_name: str) -> "KnownLeak | None":
    """No item here is known to leak otto's frame."""
    return None


# --------------------------------------------------------------------------
# answer-follow-up
# --------------------------------------------------------------------------


@pytest.mark.observable(
    "each of two follow-up calls on run, exec and a named session returns exactly its own "
    "distinct answer and exit code, and each of two application-shell calls its own value"
)
async def test_a_follow_up_returns_only_its_own_answer(resolved_cell: ResolvedCell) -> None:
    """Two follow-ups per form, each exactly its own answer; a part per form."""
    label = cell_label(resolved_cell)
    parts = Parts(label)
    async with opened(resolved_cell) as host:
        for form in forms_of(resolved_cell, stateful=False):
            async with calls_on(host, form) as call:
                with parts.part(form):
                    for _ in range(2):
                        case = follow_up(resolved_cell, fresh_token())
                        got = await call(case.command)
                        assert_own_answer(got, resolved=resolved_cell, case=case, label=label)
        if _app_shell.applicable_cell(resolved_cell):
            async with _app_shell.shell_on(host) as shell:
                with parts.part(APP_SHELL):
                    for _ in range(2):
                        case = follow_up(resolved_cell, fresh_token())
                        reply = await shell.cmd(case.command)  # value judged by assert_own_answer
                        assert_own_answer(reply, resolved=resolved_cell, case=case, label=label)
    parts.finish()


@pytest.mark.positive_control("answer-follow-up")
async def test_control_an_earlier_answer_is_refused(resolved_cell: ResolvedCell) -> None:
    """The follow-up judge passes a call's own answer and refuses an earlier one.

    Two follow-ups on ``run``: the second must pass as its own answer and be
    refused as the first's. Where the answer is the token itself, a value
    holding an earlier line before the last must be refused as the last
    line's answer.
    """
    label = cell_label(resolved_cell)
    words = resolved_cell.vocabulary
    first = follow_up(resolved_cell, fresh_token())
    second = follow_up(resolved_cell, fresh_token())
    async with opened(resolved_cell) as host, calls_on(host, RUN) as call:
        assert_own_answer(
            await call(first.command), resolved=resolved_cell, case=first, label=label
        )
        got = await call(second.command)
        assert_own_answer(got, resolved=resolved_cell, case=second, label=label)
        assert await refuses(
            lambda: assert_own_answer(got, resolved=resolved_cell, case=first, label=label)
        ), f"{label}: the follow-up judge took the second call's value as the first's"
        if words.distinct_answer_value_template == "{token}":
            many = clean(
                await call(words.multiline_command), resolved_cell, words.multiline_command
            )
            last = follow_up(resolved_cell, many.output.splitlines()[-1])
            assert await refuses(
                lambda: assert_own_answer(many, resolved=resolved_cell, case=last, label=label)
            ), f"{label}: the follow-up judge took {many.output!r} as its last line's answer"
