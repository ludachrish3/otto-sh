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
(:func:`~tests.conformance._output_cases.arm_cases`) and are judged by its
comparison (:func:`~tests.conformance._output_cases.mismatches`): the first
case of each shape (:func:`~tests.conformance._output_cases.first_of_each_shape`),
no output, one line and many lines. The whole table is the output
contract's; here each shape is asked once per terminal mode. Which shapes a
userland has is a stated fact of its vocabulary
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

from otto.host.errors import UnsupportedOptionError
from otto.host.host import BaseHost, exec_own, run_own
from otto.result import CommandResult
from tests.conformance._entry import (
    EXEC,
    has_terminal,
    issue,
    offers_no_terminal,
    opened,
    refused_terminal,
)
from tests.conformance._frame_stimuli import (
    assert_a_spliced_marker_is_refused,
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

pytestmark = [pytest.mark.asyncio, pytest.mark.conformance]

# The bed's container cells are drawn here too (tests/conformance/_container_cells.py).
CONTAINER_CELLS = True


def terminal_modes(resolved: ResolvedCell) -> "list[bool | None]":
    """The ``terminal`` values the contract sends: unset, and ``False`` where it is another mode.

    From the cell's facts. ``False`` is sent where the cell can open a
    session without a terminal
    (:func:`~tests.conformance._entry.offers_no_terminal`) and its unset
    session has one (:func:`~tests.conformance._entry.has_terminal`); on the
    local host unset already reads a pipe, so ``False`` would ask the same
    mode twice.
    """
    if offers_no_terminal(resolved) and has_terminal(resolved):
        return [None, False]
    return [None]


def _mode(terminal: "bool | None") -> str:
    return "terminal unset" if terminal is None else f"terminal={terminal}"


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
@pytest.mark.observable(
    "the value of the first output case of each shape this userland has and of a "
    "`__OTTO_<id>_BEGIN__` lookalike, under each terminal mode the cell offers, and of the "
    "one-line case through otto's own dispatcher for the entry: exact, and none of otto's "
    "frame in it or in the console, console.log or verbose.log"
)
async def test_output_of_every_shape_keeps_the_frame_hidden(
    resolved_cell: ResolvedCell, note_observable: "Callable[[str], None]"
) -> None:
    """No output, one line, many lines and a lookalike come back exact, with no frame.

    Under each terminal mode the cell offers (:func:`terminal_modes`), since
    a session without a terminal is framed differently from one with. The
    sinks are judged for this item by the capture every item of this tree
    runs inside.

    Also the one-line case once through :func:`otto.host.host.run_own` (on
    the ``run`` entry) or :func:`otto.host.host.exec_own` (on ``exec``),
    otto's own dispatchers, driven here on purpose: they are how otto sends
    the commands it writes itself (a transfer's, a probe's), and they type
    the command inside the frame's own-command wrapper, a frame no user call
    reaches.

    On a container cell, whose ``exec`` has no terminal and whose ``run`` has
    only one, the other value of ``terminal`` on the cell's entry
    (:func:`~tests.conformance._entry.refused_terminal`) must raise the
    declared refusal; the item's frame verdict judges that it leaked nothing.
    """
    label = cell_label(resolved_cell)
    mark = mint_mark()
    lookalike = lookalike_case(resolved_cell.vocabulary)
    async with opened(resolved_cell) as host:
        by_shape = shape_cases(resolved_cell, host)
        cases = [*by_shape.values(), lookalike]
        for terminal in terminal_modes(resolved_cell):
            kwargs = {} if terminal is None else {"terminal": terminal}
            got = [await issue(host, resolved_cell, case.command, **kwargs) for case in cases]
            wrong = mismatches(got, cases)
            assert not wrong, f"{label}: with {_mode(terminal)}: {wrong}"
        one_line = by_shape["one line"]
        own = await own_call(host, resolved_cell, one_line.command)
        refused = refused_terminal(resolved_cell)
        if refused is not None:
            with pytest.raises(UnsupportedOptionError):
                await issue(host, resolved_cell, one_line.command, terminal=refused)
    assert mismatches([own], [one_line]) == [], (
        f"{label}: otto's own dispatcher for {resolved_cell.entry} returned "
        f"{own.output!r} ({own.retcode}) for `{one_line.command}`"
    )
    assert_never_minted(resolved_cell, mark)
    modes = ", ".join(_mode(terminal) for terminal in terminal_modes(resolved_cell))
    refusal = "" if refused is None else f", and {_mode(refused)} refused"
    note_observable(
        f"the exact value of the first output case of each shape ({', '.join(by_shape)}) "
        f"and a lookalike marker under {modes}, and of the one-line case through otto's own "
        f"dispatcher{refusal}: none of otto's frame in a value or in the console, console.log "
        f"or verbose.log"
    )


# ==========================================================================
# POSITIVE CONTROL -- proof that this observable CAN GO RED on this cell
# ==========================================================================
# See `tests/conformance/_controls.py`. Same `entries` and `legs` markers as
# the contract: the collator judges a control's cells by its own marker.


@pytest.mark.entries("run", "exec")
@pytest.mark.legs("proxied")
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
    whose answers are wrong fails here as in the contract). That value with
    a BEGIN line of an id its session minted spliced in, which
    :func:`~tests.conformance._framing.clean` must refuse. Then the plant of
    a marker minted in this item, so otto itself logs the line as the host's
    output and returns it: ``clean`` must refuse the value, and the item's
    frame verdict (``frame_places_missing`` in ``tests/conformance/conftest.py``)
    requires the marker in all three places a person reads. The control
    passes when all of that holds. Nothing is written on the far side.
    """
    words = resolved_cell.vocabulary
    label = cell_label(resolved_cell)
    mark = mint_mark()
    async with opened(resolved_cell) as host:
        one_line = shape_cases(resolved_cell, host)["one line"]
        got = await issue(host, resolved_cell, one_line.command)
        assert mismatches([got], [one_line]) == [], f"{label}: {got.output!r} ({got.retcode})"
        assert_a_spliced_marker_is_refused(got, one_line.command, resolved_cell, ids_since(mark))
        injected = minted_marker_case(words)
        await assert_refused(
            issue(host, resolved_cell, injected.command), label, "the printed minted marker"
        )
