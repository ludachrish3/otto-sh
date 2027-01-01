"""The stimuli the frame contracts and their controls share, built once.

A lookalike marker otto never minted, a real marker minted in the item, and
the refusal of a minted marker spliced into a value: the output contract
(``test_frame_contract.py``) and the named-session contract
(``test_frame_session_contract.py``) ask each of these the same way, so each
is spelled here once.

Every assertion here carries its own message, because pytest does not
rewrite assertions in this module.
"""

import dataclasses
from collections.abc import Awaitable

from otto.host.shell_liveness import probe_markers
from otto.result import CommandResult
from otto.testing import OutputCase
from tests.conformance._expected_at import answer
from tests.conformance._framing import declare_injection, ids_since, polluted, refusal_of
from tests.conformance._output_cases import (
    ArmCases,
    arm_cases,
    first_of_each_shape,
    mismatches,
    planted_case,
)
from tests.conformance._resolved import ResolvedCell
from tests.conformance._sample import cell_label
from tests.conformance._vocabulary import OTTO_SENTINEL_PREFIX, Vocabulary

#: The id the lookalike is built from: twelve hex digits, the shape of a real
#: session id, that no session mints (:func:`assert_never_minted` checks it
#: against the item's own ids).
NEVER_MINTED_ID = "c0ffee15dead"


def lookalike_case(words: Vocabulary) -> OutputCase:
    """A command printing ``__OTTO_<id>_BEGIN__`` for an id otto never minted, and its exact value.

    The vocabulary's plant (:func:`~tests.conformance._output_cases.planted_case`):
    a ``printf`` on a POSIX shell, and on a Zephyr shell an unknown command
    the shell quotes back as ``<command>: command not found`` with ``-8``,
    which is the shape of the Zephyr frame's own marker lines.
    """
    return planted_case(words, f"{OTTO_SENTINEL_PREFIX}{NEVER_MINTED_ID}_BEGIN__")


def assert_never_minted(resolved: ResolvedCell, mark: int) -> None:
    """The lookalike's id is none of those minted since *mark*, so it is truly a lookalike."""
    assert NEVER_MINTED_ID not in ids_since(mark), (
        f"{cell_label(resolved)}: a session minted {NEVER_MINTED_ID}, the id the lookalike "
        f"was built from, so the lookalike was a real marker"
    )


def minted_marker_case(words: Vocabulary) -> OutputCase:
    """The plant of :func:`minted_marker`: a command that prints it."""
    return planted_case(words, minted_marker())


def minted_marker() -> str:
    """A BEGIN marker minted now, in this item: real frame text for something to print.

    Minted by the product's own probe mint
    (:func:`otto.host.shell_liveness.probe_markers`), which the capture
    records, so the frame check counts it as otto's; and declared as the
    item's injection (:func:`~tests.conformance._framing.declare_injection`),
    so the control's verdict requires this marker in every place a person
    reads and refuses any other.
    """
    markers = probe_markers()
    declare_injection(markers)
    return markers.begin


def assert_a_spliced_marker_is_refused(
    result: CommandResult, command: str, resolved: ResolvedCell, minted: "frozenset[str]"
) -> None:
    """*result*, with a BEGIN line of a *minted* id spliced in, is refused by ``clean``.

    Judged by :func:`~tests.conformance._framing.refusal_of`, which keeps
    nothing for the item: the splice is the control's own doing, made after
    the value came back, and the sinks never saw it.
    """
    label = cell_label(resolved)
    assert minted, (
        f"{label}: the calls minted no marker id, so the framing check had no id to "
        f"judge frame text by"
    )
    refused = refusal_of(polluted(result, minted), resolved, command)
    if refused is None:
        raise AssertionError(f"{label}: a value with a minted BEGIN line spliced in was accepted")
    assert_names_the_marker(AssertionError(refused), label, "the spliced value")


def assert_every_value_is_compared(got: CommandResult, case: OutputCase, label: str) -> None:
    """The contracts' comparison takes *got* as *case*'s, and refuses it as the SECOND of two
    with its value, its exit code or its completion alone wrong: one that reads the first only,
    or leaves one of the three out, fails here."""
    right = mismatches([got, got], [case, case])
    assert not right, f"{label}: {right}"
    wrong = {
        "value": dataclasses.replace(got, output=f"{got.output}x"),
        "exit code": dataclasses.replace(got, retcode=got.retcode + 1),
        "completion": dataclasses.replace(got, timed_out=True),
    }
    for what, planted in wrong.items():
        found = mismatches([got, planted], [case, case])
        assert len(found) == 1, (
            f"{label}: a second result whose {what} is wrong gave {found}, not one mismatch"
        )


def assert_names_the_marker(refused: AssertionError, label: str, what: str) -> None:
    """*refused* is the frame check's refusal of a marker, not some other failure."""
    assert "frame marker" in str(refused), (
        f"{label}: {what} was refused, but not for a frame marker: {refused}"
    )


async def assert_refused(call: "Awaitable[object]", label: str, what: str) -> None:
    """Awaiting *call* raises the frame check's refusal of a marker; *what* names it."""
    try:
        await call
    except AssertionError as refused:
        assert_names_the_marker(refused, label, what)
        return
    raise AssertionError(f"{label}: {what} was not refused, so the frame check missed a marker")


def cases_of(resolved: ResolvedCell) -> ArmCases:
    """The output arm *resolved*'s route runs and its cases, as the expected results say.

    THE ONE READING of it, for the output, log and frame contracts."""
    return arm_cases(resolved.vocabulary, answer(resolved, "exec-output-exact"))


def shape_cases(resolved: ResolvedCell) -> "dict[str, OutputCase]":
    """The first output case of each shape *resolved*'s arm holds, once they are the stated
    ones."""
    words = resolved.vocabulary
    by_shape = first_of_each_shape(cases_of(resolved).cases)
    assert tuple(by_shape) == words.output_shapes, (
        f"{cell_label(resolved)}: the output cases hold the shapes {tuple(by_shape)}, but the "
        f"vocabulary states {words.output_shapes}"
    )
    return by_shape
