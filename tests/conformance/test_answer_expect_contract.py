"""A command's answer is its own through ``send`` and ``expect``: each round reads its own text.

On a host just opened, three rounds each ``send`` the vocabulary's
distinct answer and ``expect`` the shell's prompt
(:attr:`~tests.conformance._vocabulary.Vocabulary.shell_prompt_pattern`).
Each round must return the text up to the prompt that followed its own
``send``: its own answer line (never the echo of its command), no earlier
round's, and no prompt before its answer, so the first round does not
return the handshake's prompt
(:func:`~tests.conformance._answer.assert_own_round`). Each round is
judged in its own parts: ``round-N-prompt`` when no prompt came,
``round-N-frame`` for a marker of otto's frame in its text, and
``round-N`` for its answer. ``send`` and ``expect`` give no exit code, so
none is asserted.

Rounds 2 and 3 are judged only after round 1 passed: a reader one round
behind fails every round after the first, so the first is the break and
the rest would only repeat it. When round 1 passes, they are asserted
plainly.

The domain is every cell on the hermetic venue and one per host and term
on the bed, of a shell with a prompt pattern and a terminal to print it
on, and on the bed both cells whose first expect was measured returning
the waiting prompt and its own answer together, which the projection
alone would not keep.
"""

import asyncio
import re
from collections.abc import Callable, Sequence

import pytest

from otto.host.host import BaseHost
from tests.conformance import _vocabulary
from tests.conformance._answer import (
    answer_domain,
    assert_own_round,
    follow_up,
    in_answer_domain,
    round_frame,
)
from tests.conformance._entry import has_terminal, opened
from tests.conformance._halves import refuses
from tests.conformance._known_failure import KnownFailure
from tests.conformance._options import fresh_token
from tests.conformance._parts import Parts
from tests.conformance._path_domain import Known, known_item_failure
from tests.conformance._resolved import ResolvedCell
from tests.conformance._sample import cell_label

pytestmark = [pytest.mark.asyncio, pytest.mark.conformance]

ROUNDS = 3
"""The rounds an item sends and expects."""

ROUND_S = 20.0
"""How long one ``expect`` waits for the prompt."""

PROMPT_AND_ANSWER_IN_ROUND_ONE = frozenset(
    {"bed-unix[test2:telnet:sftp]", "bed-unix[test4:telnet:ftp]"}
)
"""The bed cells whose first expect was measured returning the waiting prompt and its own
answer together: kept beside the projection."""

_ITEM = "test_each_expect_returns_its_own_round"

_BEHIND = Known(
    issue="#1890",
    what="the first expect after a send returns the prompt that was already waiting",
    parts=("round-1",),
)

_HANDSHAKE_TAIL = Known(
    issue="#1890",
    what="the first expect after a send returns the end of the handshake's own answer",
    parts=("round-1",),
)

_KNOWN: "dict[tuple[str, str], Known | None]" = {
    **{(_ITEM, kind): _BEHIND for kind in ("bed-unix", "bed-busybox", "loopback-ssh")},
    (_ITEM, "bed-zephyr"): _HANDSHAKE_TAIL,
}


def applies(resolved: ResolvedCell) -> bool:
    """A shell with a prompt to expect, on a terminal that shows it."""
    return resolved.vocabulary.shell_prompt_pattern is not None and has_terminal(resolved)


def drawn(space: "Sequence[ResolvedCell]", venue: str) -> "frozenset[str]":
    """The labels the draw keeps: the answer contracts' of *space*, and the two measured reading
    both in round one."""
    return answer_domain(space, venue) | PROMPT_AND_ANSWER_IN_ROUND_ONE


def applicable_cell(resolved: ResolvedCell) -> bool:
    """A cell of the answer domain, or one measured reading both in round one, with a prompt."""
    return in_answer_domain(resolved, drawn) and applies(resolved)


def asked_parts(resolved: ResolvedCell, test_name: str) -> "list[str]":
    """Every part *test_name* asks on *resolved*."""
    return [part for number in range(1, ROUNDS + 1) for part in _round_parts(number)]


def _round_parts(number: int) -> "list[str]":
    """The parts of round *number*, in order."""
    return [f"round-{number}{of}" for of in ("-prompt", "-frame", "")]


def expected_item_failure(resolved: ResolvedCell, test_name: str) -> "KnownFailure | None":
    """The first round returns what the handshake left: a prompt, or its answer's end."""
    return known_item_failure(_KNOWN, resolved, test_name)


def _prompt(resolved: ResolvedCell) -> "re.Pattern[str]":
    return _vocabulary.prompt_pattern(resolved.vocabulary)


async def _expect(host: BaseHost, pattern: "re.Pattern[str]", label: str) -> str:
    """The text up to the prompt; a prompt that never comes fails as an assertion."""
    try:
        return await host.expect(pattern, timeout=ROUND_S)
    except (asyncio.TimeoutError, TimeoutError) as late:
        raise AssertionError(f"{label}: no prompt within {ROUND_S} s") from late


# --------------------------------------------------------------------------
# answer-first-expect
# --------------------------------------------------------------------------


@pytest.mark.observable(
    "three rounds of send then expect of the shell's prompt on a host just opened, each "
    "reading its own answer line up to the prompt after it, with no earlier answer, no earlier "
    "prompt and no marker of otto's frame"
)
async def test_each_expect_returns_its_own_round(
    resolved_cell: ResolvedCell, note_observable: "Callable[[str], None]"
) -> None:
    """Three rounds; a round after a failed one is not judged."""
    label = cell_label(resolved_cell)
    pattern = _prompt(resolved_cell)
    parts = Parts(label, asked_parts(resolved_cell, _ITEM))
    earlier: "list[str]" = []
    judged = 0
    async with opened(resolved_cell) as host:
        for number in range(1, ROUNDS + 1):
            if parts.failed:
                break
            case = follow_up(resolved_cell, fresh_token())
            judged = number
            await host.send(f"{case.command}\n")
            text = None
            with parts.bounded(f"round-{number}-prompt"):
                text = await _expect(host, pattern, label)
            if text is None:
                prompt, *read_from_it = _round_parts(number)
                parts.leave(*read_from_it, after=[prompt])
                break
            with parts.bounded(f"round-{number}-frame"):
                found = round_frame(text)
                assert not found, f"{label}: round {number} read otto's frame: {found}"
            with parts.bounded(f"round-{number}"):
                assert_own_round(
                    text, pattern=pattern, answer=case.value, earlier=earlier, label=label
                )
            earlier.append(case.value)
    if judged < ROUNDS:
        later = [part for number in range(judged + 1, ROUNDS + 1) for part in _round_parts(number)]
        parts.leave(*later, after=_round_parts(judged))
        note_observable(
            f"round {judged} of send then expect failed, so rounds {judged + 1} to {ROUNDS} "
            f"were not judged"
        )
    parts.finish()


@pytest.mark.positive_control("answer-first-expect")
async def test_control_a_round_behind_is_refused(resolved_cell: ResolvedCell) -> None:
    """The round judge passes a round's own text and refuses one holding the round before.

    After one round to drain what was waiting, two rounds are sent before
    one ``expect``: its text must be refused as the later round's own, and
    the later token alone before the prompt that ended it must pass.
    """
    label = cell_label(resolved_cell)
    pattern = _prompt(resolved_cell)
    first, second, third = (follow_up(resolved_cell, fresh_token()) for _ in range(3))
    async with opened(resolved_cell) as host:
        await host.send(f"{first.command}\n")
        await _expect(host, pattern, label)
        for case in (second, third):
            await host.send(f"{case.command}\n")
        text = await _expect(host, pattern, label)

    def judged(read: str) -> Callable[[], None]:
        return lambda: assert_own_round(
            read,
            pattern=pattern,
            answer=third.value,
            earlier=[first.value, second.value],
            label=label,
        )

    assert second.value in text or third.value not in text, (
        f"{label}: two rounds sent before one expect read {text!r}, which holds only the later "
        f"round: nothing here was a round behind"
    )
    assert await refuses(judged(text)), f"{label}: the round judge took {text!r} as its own"
    prompt = pattern.search(text)
    assert prompt is not None
    own = f"{third.value}\r\n{prompt.group(0).lstrip()}"
    assert not await refuses(judged(own)), f"{label}: the round judge refused {own!r}"
