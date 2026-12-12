"""The half of the output contract that is identical on every userland.

TWO CONTRACT FILES ASK THE SAME QUESTION OF THE SAME REPLY, so they ask it in
one spelling. ``test_exec_contract.py`` runs the vocabulary's single-line
command after a failing one (to prove commands after a failure still run) and
``test_timeout_contract.py`` runs it after a timeout (to prove the session
survived); a second copy of "and the answer came back clean" would let the two
drift into asserting differently about the same thing.

WHY THESE ASSERTIONS LIVE OUTSIDE A CONTRACT FILE RATHER THAN BEING DUPLICATED
INTO BOTH: they are the part that must NOT vary per cell. The stimulus varies
-- ``printf`` on a POSIX shell, ``kernel uptime`` on a Zephyr one -- and the
expected values vary with it, but the property asserted does not, and a shared
function is the cheapest way to make that structural rather than a promise.
``tests/unit/test_conformance_bed.py`` proves it holds by running the
contracts themselves under every vocabulary against honest and lying hosts.

Every assertion here carries its own message, which is what pays for living in
a module pytest does not rewrite assertions in: the introspected
``assert a == b`` diff is unavailable, so nothing may rely on it.

Not to be confused with :mod:`otto.testing.conformance`, which asserts that
pluggable BACKEND INTERFACES conform. This tree is about HOST CONTRACTS.
"""

import dataclasses
import functools
import re
from collections.abc import Iterable, Sequence
from typing import Any

from otto.host.command_frame import SessionMarkers
from otto.host.session import _SESSION_ID_LEN
from otto.result import CommandResult, NotRunResult, Results
from tests._fixtures.profiles import Cell
from tests.conformance._resolved import ResolvedCell
from tests.conformance._sample import cell_label
from tests.conformance._vocabulary import OTTO_SENTINEL_PREFIX, Vocabulary

#: The id the product builds a frame from only to measure its length
#: (``otto.host.session``); no command is ever framed with it.
_SIZING_ID = "0" * _SESSION_ID_LEN

#: Every id ``SessionMarkers.for_session`` was called with in this process, in
#: call order. A mark is an index into it.
_MINTED: "list[str]" = []

#: The mark the current test item began at, or None outside an item; set by
#: :func:`set_item_mark`.
_ITEM_MARK: "list[int | None]" = [None]

#: How much of the text either side of a found marker a report quotes.
_CONTEXT = 20

#: A line holding only an integer: the value the Zephyr ``retval`` read-back prints.
_INTEGER_LINE = re.compile(r"-?\d+")


def watch_mints() -> None:
    """Record every id the product mints markers from, leaving what it returns untouched.

    Idempotent, so a second call does not record each mint twice. The wrap
    replaces the classmethod on the class, which every production path
    reaches it through.
    """
    if watching():
        return
    product = SessionMarkers.__dict__["for_session"].__func__

    @functools.wraps(product)
    def for_session(cls: Any, *, session_id: str) -> SessionMarkers:
        _MINTED.append(session_id)
        return product(cls, session_id=session_id)

    for_session._framing_watch = True  # type: ignore[attr-defined]
    SessionMarkers.for_session = classmethod(for_session)  # type: ignore[method-assign,assignment]


def watching() -> bool:
    """Whether :func:`watch_mints` is installed in this process."""
    return getattr(SessionMarkers.__dict__["for_session"].__func__, "_framing_watch", False)


def mint_mark() -> int:
    """A mark of how many ids were minted so far, for :func:`ids_since`."""
    return len(_MINTED)


def ids_since(mark: int) -> "frozenset[str]":
    """The ids minted after *mark*, without the sizing id."""
    return frozenset(_MINTED[mark:]) - {_SIZING_ID}


def ids_before(mark: int) -> "frozenset[str]":
    """The ids minted before *mark* and not again after it, without the sizing id."""
    return frozenset(_MINTED[:mark]) - ids_since(mark) - {_SIZING_ID}


def set_item_mark(mark: "int | None") -> None:
    """Set the mark the current test item began at; None when no item is running."""
    _ITEM_MARK[0] = mark


def frame_text(text: str, ids: "Iterable[str]") -> "str | None":
    """The first marker built from one of *ids* in *text*, quoted with its context, or None.

    A marker is ``__OTTO_<id>_`` for a minted id; text that only resembles one
    is a command's own output.
    """
    hits = []
    for session_id in ids:
        marker = f"{OTTO_SENTINEL_PREFIX}{session_id}_"
        at = text.find(marker)
        if at != -1:
            hits.append((at, at + len(marker)))
    if not hits:
        return None
    start, end = min(hits)
    return text[max(0, start - _CONTEXT) : end + _CONTEXT]


#: Any CSI sequence (ECMA-48: ``ESC [``, parameter bytes ``0-?`` -- digits,
#: ``;`` and the private-mode ``?`` --, intermediates `` -/``, one final byte
#: ``@-~``). Removed before the echo comparison, so an echoed command line
#: with an escape inside it is still recognised as the echo.
_CSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")

#: Every CSI sequence EXCEPT cursor-forward (final byte ``C``): colour, erase
#: (``\x1b[K``, ``\x1b[J``), the other cursor moves, private modes
#: (``\x1b[?25l``). Cursor-forward alone passes because the help formatter's
#: ``\x1b[17C`` at the start of a continuation line is a byte the COMMAND
#: writes, and otto keeps it -- the recordings' README,
#: ``tests/unit/host/shell_transcripts/README.md``, class (b). It is the only
#: CSI any recorded command output carries; anything else in a value is the
#: session's (a prompt, a line editor's redraw), not the command's.
_SESSION_ESCAPE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-BD-~]")


def framing_leak(output: str, command: str, *, ids: "Iterable[str] | None" = None) -> "str | None":
    """What the session added to *command*'s output, or None if it added nothing.

    THE UNIVERSAL HALF OF THE FRAMING CONTRACT: it runs on every cell, in
    every venue, whatever the userland, because none of these four artifacts
    is a property of a dialect. They are otto's own scaffolding
    (``otto.host.command_frame`` builds ``__OTTO_<id>_BEGIN__`` and the
    ``retval`` read-back; the Zephyr prompt is colourised, so ANSI is real
    here) plus the echoed command line an interactive session produces.
    ``tests/integration/host/test_embedded_host_integration.py``'s
    ``TestMultilineOutputClean`` asserts exactly this set against these very
    guests; this is that check, made venue-wide.

    THE WEAKENING IS HERE AND IS NAMED RATHER THAN HIDDEN. On a userland whose
    output the tester CHOOSES, the callers also assert exact equality, which
    additionally catches truncation, reordering, interleaving and a leaked
    shell PROMPT -- the ``vagrant@otto:~$`` measured on a loopback-ssh cell in
    this worktree is caught by nothing weaker. This function cannot see a
    prompt unless it arrives as the echoed command line or carries ANSI,
    because a prompt is not distinguishable from output in the general case
    and otto exposes no prompt string to compare against. So on a cell with no
    chosen output the framing contract is genuinely weaker, and the run's own
    parametrization ids say which cells those are.

    A marker counts only when it is built from an id otto minted (*ids*;
    None means every id minted since the current item's mark, or since the
    process began outside an item), and ``retval`` counts only in the
    read-back's position: the last two lines are ``retval`` then an integer.
    A command that prints ``__OTTO_`` text, the word ``retval`` or an
    integer of its own is output, and must come back exact.

    Returns the reason rather than a bool so the caller reports which artifact
    leaked instead of only that one did.
    """
    if ids is None:
        # Without the watch no id is ever recorded, and every frame would pass.
        assert watching(), (
            "framing_leak(ids=None) needs watch_mints() installed in this process; "
            "without it no minted id is known and no frame can be seen"
        )
        ids = ids_since(_ITEM_MARK[0] or 0)
    frame = frame_text(output, ids)
    if frame is not None:
        return f"an otto frame marker reached the caller: {frame!r}"
    escape = _SESSION_ESCAPE.search(output)
    if escape:
        return (
            f"a raw ANSI escape ({escape.group()!r}) survived; only a cursor-forward "
            f"move is the command's own output"
        )
    lines = [_CSI.sub("", raw_line).strip() for raw_line in output.splitlines()]
    if len(lines) >= 2 and lines[-2] == "retval" and _INTEGER_LINE.fullmatch(lines[-1]):
        return "the Zephyr `retval` read-back leaked in as the last two lines of output"
    for line in lines:
        if line == command:
            return f"the session echoed the command line back ({command!r})"
    return None


def assert_single_line_answer(output: str, words: Vocabulary, cell: Cell, what: str) -> None:
    """The vocabulary's single-line command answered, and nothing else came back.

    THE SAME THREE-TIER SHAPE AS THE MULTI-LINE FRAMING CONTRACT, for the same
    reason. Non-empty and framing-clean on EVERY cell; exact equality where
    the vocabulary chose the output; and a SHAPE where it could not. The shape
    is what recovers strength on a Zephyr cell: ``kernel uptime`` is a clock
    and cannot be pinned, but a reply with no integer in it is not an uptime
    -- so an empty answer, a prompt, or the previous command's output still
    fails, which a bare "nothing leaked" would not.

    *what* names the moment being measured ("the command after the failure",
    "the command after the timeout") so one failure line says which contract
    was asking.

    *output* is compared as it is, with no strip: a command's ``output`` is exact
    (``docs/architecture/utilities/results.md``) and a Zephyr frame already
    trims its output, so a padded answer is a contract failure to report.
    """
    assert output, (
        f"{cell}: {what} produced no output at all; `{words.single_line_command}` "
        f"answers on every host this contract runs against"
    )
    leak = framing_leak(output, words.single_line_command)
    assert leak is None, f"{cell}: {what} -- {leak} -- {output!r}"

    if words.single_line_expected is not None:
        assert output == words.single_line_expected, (
            f"{cell}: {what} returned {output!r}, not {words.single_line_expected!r}"
        )
    if words.single_line_pattern is not None:
        assert re.search(words.single_line_pattern, output), (
            f"{cell}: {what} returned {output!r}, which does not match the shape "
            f"`{words.single_line_pattern}` that `{words.single_line_command}` answers in"
        )


def assert_lookalike_is_output(result: CommandResult, words: Vocabulary, cell: Cell) -> None:
    """The vocabulary's lookalike marker came back as the command's own output.

    :attr:`~tests.conformance._vocabulary.Vocabulary.sentinel_plant_command`
    prints text that starts like a frame marker but is built from no id otto
    minted, so it is output: it must arrive, and exactly where the vocabulary
    pins it. On a Zephyr shell the printer is an unknown command the shell
    quotes back, whose error text is not pinned, so there only its arrival is
    required.
    """
    assert OTTO_SENTINEL_PREFIX in result.output, (
        f"{cell}: `{words.sentinel_plant_command}` was supposed to put "
        f"{OTTO_SENTINEL_PREFIX!r} into its own output and the reply was {result.output!r} "
        f"-- the plant did not land, so nothing about the leak detector is proved here"
    )
    if words.sentinel_plant_expected is not None:
        assert result.output == words.sentinel_plant_expected, (
            f"{cell}: the lookalike came back as {result.output!r}, not "
            f"{words.sentinel_plant_expected!r}"
        )


def clean(result: CommandResult, resolved: ResolvedCell, command: str) -> CommandResult:
    """*result*, once its output is shown to carry none of the session's frame.

    Every command value a contract reads passes through here, so a frame that
    reaches only the value -- under a log mode where no sink sees it -- is
    still refused. A dry run's result printed nothing (reading its output
    raises), so there is nothing to judge.
    """
    return clean_labelled(result, cell_label(resolved), command)


def clean_labelled(result: CommandResult, label: str, command: str) -> CommandResult:
    """:func:`clean` for a value read where no resolved cell is in scope; *label* names it.

    The one judging core: :func:`clean` and :func:`clean_each` call it.
    """
    if isinstance(result, NotRunResult):
        return result
    leak = framing_leak(result.output, command)
    assert leak is None, f"{label}: `{command}` -- {leak} -- {result.output!r}"
    return result


def clean_each(results: Results, resolved: ResolvedCell, commands: "Sequence[str]") -> Results:
    """*results*, once each entry has passed :func:`clean` against the command issued for it.

    *commands* is the list the caller issued, not the product's record of it,
    so the echo check compares against what the test sent. Only the entries
    that came back are judged, by position; how many came back is the
    sequence contract's own question.
    """
    label = cell_label(resolved)
    for index, result in enumerate(results):
        clean_labelled(result, label, commands[index])
    return results


def polluted(result: CommandResult, ids: "Iterable[str]") -> CommandResult:
    """A copy of *result* whose output has a minted BEGIN line inserted after its first line.

    The real scaffolding, spliced in after parsing, for a control to prove
    :func:`clean` refuses it.
    """
    minted = sorted(ids)
    assert minted, "polluted() needs a minted id to build the real scaffolding from"
    session_id = minted[0]
    begin = f"{OTTO_SENTINEL_PREFIX}{session_id}_BEGIN__"
    head, sep, tail = result.output.partition("\n")
    output = f"{head}\n{begin}{sep}{tail}" if sep else f"{head}\n{begin}"
    return dataclasses.replace(result, output=output)
