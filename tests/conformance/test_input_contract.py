"""What a typed command owes its caller: it reaches the shell byte for byte, or is refused whole.

``run`` and ``exec`` both TYPE a command into a shell session. A command
holding printable ASCII punctuation, a TAB and UTF-8 text reaches the shell
byte for byte, on every session, terminal or not. A command holding a control
character a terminal acts on (BEL here, ``\\x07``) is a different case by the
session's mode, and the expected outcome is selected by it
(:func:`~tests.conformance._entry.has_terminal`, read off the cell's facts,
never the route): where the session reads a pipe the byte arrives intact;
where it reads a terminal otto refuses the command with
:class:`~otto.host.errors.UntypableCommandError` before typing anything, and
the host answers the next command.

What the shell received is read back by the shell itself: the vocabulary's
``typed_checksum_template`` prints the MD5 of its argument, which this
contract compares with the MD5 of the argument it sent, so the comparison
never trusts how otto reads the output back.

WHAT THIS CONTRACT IS ABOUT, declared rather than assumed: see
:func:`applicable_cell`.
"""

import hashlib
import shlex
import string
from collections.abc import Callable, Sequence
from functools import partial
from typing import NamedTuple

import pytest

from otto.host.errors import UntypableCommandError
from otto.host.host import BaseHost
from otto.result import CommandResult
from tests.conformance._entry import issue, opened
from tests.conformance._expected_at import refusal
from tests.conformance._framing import assert_single_line_answer
from tests.conformance._marks import Mark, mark_for, mark_is_there, mark_removed
from tests.conformance._parts import assert_refused_because
from tests.conformance._resolved import ResolvedCell

pytestmark = [pytest.mark.asyncio, pytest.mark.conformance]

PRINTABLE_ARGUMENT = f"{string.punctuation}\tx\théllo wörld ✓ 日本語"
"""Every printable ASCII punctuation character, two TABs and UTF-8 text (two-, three-byte)."""

BEL_ARGUMENT = "a\x07b"
"""An argument holding BEL, a control character a terminal acts on and a pipe passes."""

BANG_WORD = "!word"
"""A word typed UNQUOTED: a history event to interactive bash or zsh, literal in a script."""

COMMENT = "# it's a comment"
"""A comment typed after the command: an ordinary word to an interactive zsh, whose
apostrophe would open a quote (#1346). In a script it is ignored."""


def applicable_cell(resolved: ResolvedCell) -> bool:
    """A shell with a command that checks its own argument (``typed_checksum_template``).

    A vocabulary with no ``typed_checksum_template`` has no command that reads
    its own argument back as data: the Zephyr shell quotes an unknown command
    back through its line editor, which also takes a TAB as completion, so no
    firmware command can show which bytes arrived.
    """
    return resolved.vocabulary.typed_checksum_template is not None


def checksum_command(resolved: ResolvedCell, spelled: str) -> str:
    """The vocabulary's command printing the MD5 of the shell word *spelled*.

    *spelled* is the argument as the shell must read it: quoted by the caller
    (``shlex.quote``), or a bare word a script reads as itself.
    """
    template = resolved.vocabulary.typed_checksum_template
    assert template is not None, f"{resolved.cell}: the domain admitted a cell with no checksum"
    return template.format(arg=spelled)


def md5_of(argument: str) -> str:
    """The MD5 of *argument*'s UTF-8 bytes, as ``md5sum`` prints it."""
    return hashlib.md5(argument.encode("utf-8"), usedforsecurity=False).hexdigest()


def checksum_answer(result: CommandResult) -> str:
    """The first field of *result*'s output: the checksum, without ``md5sum``'s file name."""
    fields = result.output.split()
    return fields[0] if fields else ""


async def _arrived(
    host: BaseHost, resolved: ResolvedCell, argument: str, command: "str | None" = None
) -> str:
    """The checksum the shell computed over *argument*, as typed through *resolved*'s entry.

    *command* is the line typed, when it is not the argument's quoted checksum.
    """
    typed = command if command is not None else checksum_command(resolved, shlex.quote(argument))
    result = await issue(host, resolved, typed)
    assert result.is_ok, f"{resolved.cell}: the checksum command failed -- {result!r}"
    return checksum_answer(result)


class Arrival(NamedTuple):
    """One argument that was typed, and what the shell read of it."""

    argument: str
    checksum: str
    wrong: str
    """What it is, in the item's words, where the two are not the same."""


def assert_arrived(arrivals: "Sequence[Arrival]", label: str) -> None:
    """Each argument reached the shell byte for byte: every one is judged, not only the first."""
    wrong = [
        f"{one.wrong}: MD5 {one.checksum!r}, sent {md5_of(one.argument)!r}"
        for one in arrivals
        if one.checksum != md5_of(one.argument)
    ]
    assert not wrong, f"{label}: {'; '.join(wrong)}"


async def _answers_afterwards(host: BaseHost, resolved: ResolvedCell) -> None:
    words = resolved.vocabulary
    afterwards = await issue(host, resolved, words.single_line_command)
    assert_single_line_answer(
        afterwards.output, words, resolved.cell, "the command after the typed input"
    )


@pytest.mark.entries("run", "exec")
@pytest.mark.observable(
    "the MD5 the shell computes over an argument of ASCII punctuation, TABs and UTF-8 text, "
    "over an unquoted `!word` and over a word with a `#` comment after the command, then "
    "whether `{words.single_line_command}` answers on the same host"
)
async def test_a_typed_command_reaches_the_shell_byte_for_byte(
    resolved_cell: ResolvedCell, note_observable: "Callable[[str], None]"
) -> None:
    """Printable text arrives intact on every session, a terminal or not."""
    async with opened(resolved_cell) as host:
        printable = await _arrived(host, resolved_cell, PRINTABLE_ARGUMENT)
        bang = await _arrived(
            host, resolved_cell, BANG_WORD, checksum_command(resolved_cell, BANG_WORD)
        )
        commented = await _arrived(
            host, resolved_cell, "kept", f"{checksum_command(resolved_cell, 'kept')} {COMMENT}"
        )
        await _answers_afterwards(host, resolved_cell)
    arrivals = [
        Arrival(
            PRINTABLE_ARGUMENT, printable, "the shell received other bytes than the command held"
        ),
        Arrival(
            BANG_WORD, bang, f"an unquoted {BANG_WORD!r} was not read literally, as a script does"
        ),
        Arrival("kept", commented, f"{COMMENT!r} after the command was not read as a comment"),
    ]
    assert_arrived(arrivals, str(resolved_cell.cell))
    note_observable(
        f"the MD5 the shell computes over punctuation, TABs and UTF-8 text, an unquoted "
        f"`!word` and a word before a `#` comment; and "
        f"`{resolved_cell.vocabulary.single_line_command}` answered afterwards"
    )


def marked_command(resolved: ResolvedCell, mark: Mark, argument: str) -> str:
    """A command that leaves *mark* and then checksums *argument*.

    Its first half runs on its own whatever the argument holds, so a mark that is there says
    that some of the command was typed, which the next command answering would not.
    """
    return f"{mark.leave}; {checksum_command(resolved, shlex.quote(argument))}"


REFUSAL = UntypableCommandError
"""What a command that cannot be typed is refused with."""


async def assert_refused_whole(
    host: BaseHost, resolved: ResolvedCell, mark: Mark, command: str
) -> None:
    """*command*, which would leave *mark*, is refused as untypable, and no part of it ran."""
    try:
        answer = await issue(host, resolved, command)
    except REFUSAL:
        answer = None
    assert answer is None, f"{resolved.cell}: {command!r} was not refused; {answer!r}"
    await assert_no_mark(host, resolved, mark)


async def assert_no_mark(host: BaseHost, resolved: ResolvedCell, mark: Mark) -> None:
    """The device answers that *mark* is absent: nothing of the command was typed."""
    assert not await mark_is_there(host, resolved, mark), (
        f"{resolved.cell}: after the refusal `{mark.check}` found the mark: part of the refused "
        f"command was typed"
    )


@pytest.mark.entries("run", "exec")
@pytest.mark.observable(
    "what becomes of a command holding BEL: the MD5 the shell computes over its argument, or "
    "otto's refusal of it and the absence of the mark its first half would leave; then "
    "whether `{words.single_line_command}` answers on the same host"
)
async def test_a_command_holding_a_control_character_arrives_or_is_refused_whole(
    resolved_cell: ResolvedCell, note_observable: "Callable[[str], None]"
) -> None:
    """BEL arrives intact where the session reads a pipe, and is refused where a terminal does."""
    async with opened(resolved_cell) as host:
        if refusal(resolved_cell, "typed-input-bel"):
            mark = mark_for(resolved_cell, "typed-input")
            command = marked_command(resolved_cell, mark, BEL_ARGUMENT)
            async with mark_removed(host, resolved_cell, mark):
                await assert_refused_whole(host, resolved_cell, mark, command)
            seen = "a terminal: a BEL refused, and the mark the refused command would leave absent"
        else:
            bel = await _arrived(host, resolved_cell, BEL_ARGUMENT)
            what = "a BEL typed into a session without a terminal did not arrive intact"
            assert_arrived([Arrival(BEL_ARGUMENT, bel, what)], str(resolved_cell.cell))
            seen = "no terminal: a BEL arrived intact"
        await _answers_afterwards(host, resolved_cell)
    note_observable(
        f"{seen}; and `{resolved_cell.vocabulary.single_line_command}` answered afterwards"
    )


async def _assert_the_checksum_moves(host: BaseHost, resolved: ResolvedCell, argument: str) -> None:
    """The shell's checksum is *argument*'s, and another one once its last byte is changed; and
    the judge refuses that one as *argument*'s, though the one before it is right."""
    changed = argument[:-1] + "x"
    sent = await _arrived(host, resolved, argument)
    other = await _arrived(host, resolved, changed)
    right = Arrival(argument, sent, "the argument did not arrive")
    label = str(resolved.cell)
    assert_arrived([right, Arrival(changed, other, "the changed argument did not arrive")], label)
    wrong = Arrival(argument, other, "a changed byte arrived")
    await assert_refused_because(
        partial(assert_arrived, [right, wrong], label), "a changed byte arrived", label
    )


@pytest.mark.entries("run", "exec")
@pytest.mark.positive_control("typed-input")
async def test_control_the_checksum_comparison_sees_one_changed_byte(
    resolved_cell: ResolvedCell,
) -> None:
    """The contract's checksum moves with one byte of the argument, and matches the one sent.

    Fails a host whose checksum command answers one value whatever it was
    given, on which the contract's equality could not go red.
    """
    async with opened(resolved_cell) as host:
        await _assert_the_checksum_moves(host, resolved_cell, PRINTABLE_ARGUMENT)


@pytest.mark.entries("run", "exec")
@pytest.mark.positive_control("typed-input-bel")
async def test_control_a_command_that_was_typed_in_part_is_seen(
    resolved_cell: ResolvedCell,
) -> None:
    """Where BEL is owed a refusal: the same marked command without the BEL runs, so its mark is
    there, and the contract's judges say of it that it was not refused, and that part of it was
    typed. Elsewhere the checksum moves with the byte after the BEL.
    """
    async with opened(resolved_cell) as host:
        if refusal(resolved_cell, "typed-input-bel") is None:
            await _assert_the_checksum_moves(host, resolved_cell, BEL_ARGUMENT)
            return
        label = f"{resolved_cell.cell}: a command the host ran"
        mark = mark_for(resolved_cell, "typed-input")
        typed = marked_command(resolved_cell, mark, BEL_ARGUMENT.replace("\x07", ""))
        async with mark_removed(host, resolved_cell, mark):
            await assert_refused_because(
                assert_refused_whole(host, resolved_cell, mark, typed), "was not refused", label
            )
            # The mark is there now, so the command that is refused is judged as typed in part.
            refused = marked_command(resolved_cell, mark, BEL_ARGUMENT)
            await assert_refused_because(
                assert_refused_whole(host, resolved_cell, mark, refused),
                "part of the refused command was typed",
                label,
            )
