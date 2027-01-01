"""What a named session owes a person reading its output: none of otto's frame.

The named-session half of the frame contract (``test_frame_contract.py`` is
the ``run``/``exec`` half): a session opened with ``host.open_session(name)``
frames its commands as the default session does, and the frame must reach
neither a value read through its handle nor the console, ``console.log`` or
``verbose.log``. The one-line and many-line output cases and the lookalike
marker are sent through the handle and judged exactly, each value through
:func:`~tests.conformance._framing.clean`.

A cell whose host sits on a console that serves one client is outside this
contract for now (:func:`applicable_cell`): a named session there is a
second connection to that console, which the product documents as refused
(``otto.host.embedded_host``'s module docstring), and dialling it from the
bed can leave a Zephyr guest refusing every connection (issue #260,
``tests/conformance/_console_safety.py``). Asserting that declared refusal
is separate work.

Not to be confused with :mod:`otto.testing.conformance`, which asserts that
pluggable backend interfaces conform. This tree is about host contracts.
"""

from collections.abc import Callable

import pytest

from otto.host.host import BaseHost
from tests.conformance._console_safety import opens_a_single_client_console
from tests.conformance._entry import opened
from tests.conformance._expected_at import refusal
from tests.conformance._frame_stimuli import (
    assert_a_spliced_marker_is_refused,
    assert_every_value_is_compared,
    assert_never_minted,
    assert_refused,
    lookalike_case,
    minted_marker_case,
    shape_cases,
)
from tests.conformance._framing import clean, ids_since
from tests.conformance._mints import mint_mark
from tests.conformance._output_cases import mismatches
from tests.conformance._resolved import ResolvedCell
from tests.conformance._sample import cell_label
from tests.conformance._terminals import (
    assert_refused_by_name,
    assert_the_refusal_judge_refuses,
    by_default,
    terminal_keyword,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.conformance]

# The bed's container cells are drawn here too (tests/conformance/_container_cells.py).
CONTAINER_CELLS = True

SESSION_NAME = "otto-cf-frame"
"""The name the contract opens its named session under."""

SESSION_SHAPES = ("one line", "many lines")
"""The shapes the contract sends through the named session's handle."""


def applicable_cell(resolved: ResolvedCell) -> bool:
    """Whether a named session may be opened on *resolved*: not on a single-client console.

    The one predicate :func:`~tests.conformance._console_safety.opens_a_single_client_console`
    decides it; the module docstring says why those cells are outside.
    """
    return not opens_a_single_client_console(resolved)


async def open_and_leave(host: BaseHost, resolved: ResolvedCell) -> str:
    """Open the named session with *resolved*'s ``terminal`` value and close it again."""
    async with host.open_session(SESSION_NAME, **terminal_keyword(resolved)):
        return "a session"


@pytest.mark.entries("session")
@pytest.mark.legs("proxied")
@pytest.mark.terminals("unset", "refused")
@pytest.mark.observable(
    "the value of a one-line and a many-line output case and of a `__OTTO_<id>_BEGIN__` "
    "lookalike through a session opened with `open_session`: exact, and none of otto's frame "
    "in it or in the console, console.log or verbose.log; or, for a `terminal` value the host's "
    "sessions refuse, its refusal and none of otto's frame in any of the three"
)
async def test_a_named_session_keeps_the_frame_hidden(
    resolved_cell: ResolvedCell, note_observable: "Callable[[str], None]"
) -> None:
    """A named session's values carry no frame and come back exact, and its frame reaches no sink.

    A ``terminal`` value the host's sessions refuse is refused at ``open_session``,
    on a host whose default named session has answered, so there is a frame a
    refusal could leak; the item's frame verdict judges that it leaked nothing.
    """
    label = cell_label(resolved_cell)
    mark = mint_mark()
    lookalike = lookalike_case(resolved_cell.vocabulary)
    async with opened(resolved_cell) as host:
        by_shape = shape_cases(resolved_cell)
        refused = refusal(resolved_cell, "frame-session") is not None
        shapes = SESSION_SHAPES[:1] if refused else SESSION_SHAPES
        cases = [*(by_shape[shape] for shape in shapes), lookalike]
        async with host.open_session(SESSION_NAME) as session:
            got = [
                clean((await session.run(case.command)).only, resolved_cell, case.command)
                for case in cases
            ]
        if refused:
            await assert_refused_by_name(open_and_leave(host, resolved_cell), resolved_cell)
    wrong = mismatches(got, cases)
    assert not wrong, f"{label}: through the named session {SESSION_NAME!r}: {wrong}"
    assert_never_minted(resolved_cell, mark)
    if refused:
        note_observable(
            f"open_session({SESSION_NAME!r}, terminal={resolved_cell.terminal}): refused, and "
            f"none of otto's frame in the console, console.log or verbose.log"
        )
        return
    note_observable(
        f"the exact value of a one-line and a many-line output case and a lookalike marker "
        f"through the named session {SESSION_NAME!r}: none of otto's frame in a value or in "
        f"the console, console.log or verbose.log"
    )


# ==========================================================================
# POSITIVE CONTROL -- proof that this observable CAN GO RED on this cell
# ==========================================================================


@pytest.mark.entries("session")
@pytest.mark.legs("proxied")
@pytest.mark.terminals("unset", "refused")
@pytest.mark.positive_control("frame-session")
@pytest.mark.frame_leak_expected(
    "the control has the named session print a marker minted in the item, to prove the "
    "value check refuses it and the console, console.log and verbose.log each show it"
)
async def test_control_a_frame_in_a_named_session_is_refused_and_seen_in_every_sink(
    resolved_cell: ResolvedCell,
) -> None:
    """The contract's control, through the named session's handle.

    Three calls through the handle: the one-line case, exact, and refused once it is made
    wrong (:func:`assert_every_value_is_compared`); that value
    with a BEGIN line of an id the session minted spliced in, which
    :func:`~tests.conformance._framing.clean` must refuse; and the plant of a
    marker minted in this item, so otto logs the line as the session's
    output and returns it: ``clean`` must refuse the value, and the item's
    frame verdict requires the marker in the console, ``console.log`` and
    ``verbose.log``. Nothing is written on the far side.

    Where the item's ``terminal`` value is refused, no session of it can print a
    marker: the three go through the default named session on the same host, which
    proves the leak check, and the refusal's judge is handed that session's
    opening, which it must not take for a refusal.
    """
    words = resolved_cell.vocabulary
    label = cell_label(resolved_cell)
    mark = mint_mark()
    async with opened(resolved_cell) as host:
        one_line = shape_cases(resolved_cell)["one line"]
        if refusal(resolved_cell, "frame-session") is not None:
            await assert_the_refusal_judge_refuses(
                open_and_leave(host, by_default(resolved_cell)), resolved_cell
            )
        async with host.open_session(SESSION_NAME) as session:
            got = clean((await session.run(one_line.command)).only, resolved_cell, one_line.command)
            assert_every_value_is_compared(got, one_line, label)
            minted = ids_since(mark)
            assert_a_spliced_marker_is_refused(got, one_line.command, resolved_cell, minted)
            injected = minted_marker_case(words)

            async def printed() -> None:
                clean((await session.run(injected.command)).only, resolved_cell, injected.command)

            await assert_refused(printed(), label, "the minted marker the session printed")
