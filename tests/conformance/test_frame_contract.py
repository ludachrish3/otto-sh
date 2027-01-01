"""What every host owes a person reading a command's output: none of otto's frame.

otto types each command inside a frame of its own (``__OTTO_<id>_BEGIN__``
and its kin, ``otto.host.command_frame``) and cuts the command's output out
of it. The frame is otto's business and never a person's: it must not reach
a call's value, and it must not reach the console, ``console.log`` or
``verbose.log``. Every item of this tree is already watched for the second
half (``tests/conformance/conftest.py``'s ``_frame_capture``, which fails any
item whose sinks received frame text); this contract is one whose subject it
is, so it drives the shapes of output a frame is most likely to be cut
wrongly around and reads every value through
:func:`~tests.conformance._framing.clean`. The named-session half is
``test_frame_session_contract.py``.

The output cases come from the output contract's selection
(:func:`~tests.conformance._frame_stimuli.cases_of`) and are judged by its
comparison (:func:`~tests.conformance._output_cases.mismatches`): the first
case of each shape (:func:`~tests.conformance._output_cases.first_of_each_shape`),
no output, one line and many lines. The whole table is the output
contract's; here each shape is asked once per terminal mode, one item each:
unset, the value that gives another mode where the cell has one, since a session without a
terminal is framed differently from one with, and the value a container's entry refuses.
Which shapes a userland has is a stated fact of its vocabulary
(:attr:`~tests.conformance._vocabulary.Vocabulary.output_shapes`), and the
contract requires it ran exactly those: every POSIX shell and the
``zephyr27_fat`` guest have all three, the other Zephyr guests have no
command that prints nothing.

The lookalike is a line of a marker's shape, ``__OTTO_<12 hex>_BEGIN__``,
for an id otto never minted
(:func:`~tests.conformance._frame_stimuli.lookalike_case`). It is output and
must come back exact on every family: printed by ``printf`` on a POSIX
shell, and quoted back by a Zephyr shell as ``<it>: command not found`` with
``-8``.

Not to be confused with :mod:`otto.testing.conformance`, which asserts that
pluggable backend interfaces conform. This tree is about host contracts.
"""

from collections.abc import Callable

import pytest

from otto.host.host import BaseHost, exec_own, run_own
from otto.result import CommandResult
from tests.conformance._entry import EXEC, issue, opened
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
    described,
    terminal_keyword,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.conformance]

# The bed's container cells are drawn here too (tests/conformance/_container_cells.py).
CONTAINER_CELLS = True


async def own_call(host: BaseHost, resolved: ResolvedCell, command: str) -> CommandResult:
    """*command* through otto's own dispatcher for the cell's entry, its value judged.

    :func:`otto.host.host.exec_own` on the ``exec`` entry,
    :func:`otto.host.host.run_own` on ``run``, so each item asks its own
    entry's dispatcher and no other.
    """
    if resolved.entry == EXEC:
        return clean(await exec_own(host, command), resolved, command)
    return clean((await run_own(host, command)).only, resolved, command)


@pytest.mark.entries("run", "exec")
@pytest.mark.legs("proxied")
@pytest.mark.terminals("unset", "another", "refused")
@pytest.mark.observable(
    "the value of the first output case of each shape this userland has and of a "
    "`__OTTO_<id>_BEGIN__` lookalike, under one terminal mode, and of the one-line case "
    "through otto's own dispatcher for the entry: exact, and none of otto's frame in it or in "
    "the console, console.log or verbose.log; or, for a value the entry refuses, its refusal "
    "and none of otto's frame in any of the three"
)
async def test_output_of_every_shape_keeps_the_frame_hidden(
    resolved_cell: ResolvedCell, note_observable: "Callable[[str], None]"
) -> None:
    """No output, one line, many lines and a lookalike come back exact, with no frame.

    The sinks are judged for this item by the capture every item of this tree
    runs inside.

    With ``terminal`` unset, also the one-line case once through
    :func:`otto.host.host.run_own` (on the ``run`` entry) or
    :func:`otto.host.host.exec_own` (on ``exec``), otto's own dispatchers,
    driven here on purpose: they are how otto sends the commands it writes
    itself (a transfer's, a probe's), and they type the command inside the
    frame's own-command wrapper, a frame no user call reaches. They take no
    ``terminal``.

    A value the entry refuses is refused on a host that has answered a call, so
    there is a frame a refusal could leak; the item's frame verdict judges that
    it leaked nothing.
    """
    label, asked = cell_label(resolved_cell), described(resolved_cell.terminal)
    mark = mint_mark()
    async with opened(resolved_cell) as host:
        by_shape = shape_cases(resolved_cell)
        one_line = by_shape["one line"]
        if refusal(resolved_cell, "frame-output") is not None:
            before = await issue(host, resolved_cell, one_line.command)
            assert mismatches([before], [one_line]) == [], f"{label}: {before!r}"
            await assert_refused_by_name(
                issue(host, resolved_cell, one_line.command, **terminal_keyword(resolved_cell)),
                resolved_cell,
            )
            note_observable(
                f"{asked}: refused, and none of otto's frame in the console, console.log or "
                f"verbose.log"
            )
            return
        cases = [*by_shape.values(), lookalike_case(resolved_cell.vocabulary)]
        keyword = terminal_keyword(resolved_cell)
        got = [await issue(host, resolved_cell, case.command, **keyword) for case in cases]
        wrong = mismatches(got, cases)
        assert not wrong, f"{label}: with {asked}: {wrong}"
        own = ""
        if resolved_cell.terminal is None:
            answer = await own_call(host, resolved_cell, one_line.command)
            assert mismatches([answer], [one_line]) == [], (
                f"{label}: otto's own dispatcher for {resolved_cell.entry} returned "
                f"{answer.output!r} ({answer.retcode}) for `{one_line.command}`"
            )
            own = ", and of the one-line case through otto's own dispatcher"
    assert_never_minted(resolved_cell, mark)
    note_observable(
        f"the exact value of the first output case of each shape ({', '.join(by_shape)}) "
        f"and a lookalike marker under {asked}{own}: none of otto's frame in a value or in the "
        f"console, console.log or verbose.log"
    )


# ==========================================================================
# POSITIVE CONTROL -- proof that this observable CAN GO RED on this cell
# ==========================================================================
# See `tests/conformance/_controls.py`. Same `entries` and `legs` markers as
# the contract: the collator judges a control's cells by its own marker.


@pytest.mark.entries("run", "exec")
@pytest.mark.legs("proxied")
@pytest.mark.terminals("unset", "another", "refused")
@pytest.mark.positive_control("frame-output")
@pytest.mark.frame_leak_expected(
    "the control has the host print a marker minted in the item, to prove the value "
    "check refuses it and the console, console.log and verbose.log each show it"
)
async def test_control_a_frame_in_output_is_refused_and_seen_in_every_sink(
    resolved_cell: ResolvedCell,
) -> None:
    """A minted marker spliced into a value is refused, and one a command prints is everywhere.

    Three calls. The one-line case, which must come back exact (so a host
    whose answers are wrong fails here as in the contract), and which the comparison must
    refuse once it is made wrong (:func:`assert_every_value_is_compared`). That value with
    a BEGIN line of an id its session minted spliced in, which
    :func:`~tests.conformance._framing.clean` must refuse. Then the plant of
    a marker minted in this item, so otto itself logs the line as the host's
    output and returns it: ``clean`` must refuse the value, and the item's
    frame verdict (``frame_places_missing`` in ``tests/conformance/conftest.py``)
    requires the marker in all three places a person reads. The control
    passes when all of that holds. Nothing is written on the far side.

    Each call asks for the item's own ``terminal`` value. Where that one is
    refused no call of it answers, so the three go through the mode the entry has,
    on the same host, which proves the leak check; and the refusal's judge is handed
    a call the host accepts, which it must not take for a refusal.
    """
    words = resolved_cell.vocabulary
    label = cell_label(resolved_cell)
    mark = mint_mark()
    async with opened(resolved_cell) as host:
        one_line = shape_cases(resolved_cell)["one line"]
        answered = resolved_cell
        if refusal(resolved_cell, "frame-output") is not None:
            answered = by_default(resolved_cell)
            await assert_the_refusal_judge_refuses(
                issue(host, answered, one_line.command), resolved_cell
            )
        keyword = terminal_keyword(answered)
        got = await issue(host, answered, one_line.command, **keyword)
        assert_every_value_is_compared(got, one_line, label)
        assert_a_spliced_marker_is_refused(got, one_line.command, resolved_cell, ids_since(mark))
        injected = minted_marker_case(words)
        await assert_refused(
            issue(host, answered, injected.command, **keyword), label, "the printed minted marker"
        )
