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

import contextlib
import dataclasses
import re
from collections.abc import Iterable, Iterator, Sequence
from typing import TypeVar

from rich.text import Text

from otto.host._pty_relay import PID_MARK
from otto.host.command_frame import SessionMarkers
from otto.host.host import BaseHost
from otto.result import CommandResult, NotRunResult, Results, ShellResult
from tests._fixtures.profiles import Cell
from tests.conformance._mints import ids_since, watching
from tests.conformance._resolved import ResolvedCell
from tests.conformance._sample import cell_label
from tests.conformance._vocabulary import OTTO_SENTINEL_PREFIX, Vocabulary

#: The mark the current test item began at, or None outside an item; set by
#: :func:`set_item_mark`.
_ITEM_MARK: "list[int | None]" = [None]

#: otto's scaffolding that starts like a marker and carries no id: the first
#: line the local terminal relay prints (``otto.host._pty_relay``), read off
#: the stream by the session. Refused wherever it is found, whatever the ids.
#: The only other ``__OTTO_`` text in the product is the coverage report's
#: page script, which no session writes on a line.
FIXED_TOKENS: "tuple[str, ...]" = (PID_MARK.strip(),)

#: What the current item's values were found to carry (:func:`clean` and
#: its siblings), kept until :func:`take_value_findings` reads them.
_VALUE_FINDINGS: "list[Finding]" = []

#: Where a child process of the current item (an ``otto`` run on a pty) was
#: found to carry the frame (:func:`add_child_findings`), kept until
#: :func:`take_child_findings` reads them.
_CHILD_FINDINGS: "list[Finding]" = []

#: The two files otto's sinks write, as the sink findings name them.
SINK_FILES: "tuple[str, ...]" = ("console.log", "verbose.log")

#: The places a person reads in this process: the console stream and the two
#: files. A control's own marker must reach each of them unless it declares
#: other places (:func:`declare_injection`).
PERSON_PLACES: "tuple[str, ...]" = ("console", *SINK_FILES)

#: The markers the current item's control declared it injects, each with the
#: places it must be found in (:func:`declare_injection`), kept until
#: :func:`take_injections` reads them.
_INJECTED: "dict[str, tuple[str, ...]]" = {}


@dataclasses.dataclass(frozen=True)
class Finding:
    """One piece of otto's frame found in one place a person or a caller reads."""

    place: str
    """Where: ``console``, ``console.log``, ``verbose.log``, ``record <logger> <level>``,
    ``output record <logger> <level>``, ``value`` for a command's value, or, for a
    child ``login``, ``terminal`` and ``session.log``."""

    marker: "str | None"
    """The marker found (``__OTTO_<id>_`` or a :data:`FIXED_TOKENS` entry), or None for
    a value artifact that is not a marker (an escape, the echo, a status read-back)."""

    quote: str
    """The text around it, or, for a value, the reason and the command."""

    kind: str = ""
    """The marker's kind, the word after its prefix (``BEGIN``, ``END``, ``READY``), where the
    finding names one (:func:`frame_kinds`); empty otherwise."""

    @property
    def line(self) -> str:
        """The finding as a report prints it: ``<place>: <quote>``."""
        return f"{self.place}: {self.quote}"


#: How much of the text either side of a found marker a report quotes.
_CONTEXT = 20

#: A line holding only an integer: the value a status read-back (Zephyr's ``retval``) prints.
_INTEGER_LINE = re.compile(r"-?\d+")


def set_item_mark(mark: "int | None") -> None:
    """Set the mark the current test item began at; None when no item is running.

    Either way the item state (value findings, child findings, declared
    injections) starts empty.
    """
    _ITEM_MARK[0] = mark
    _VALUE_FINDINGS.clear()
    _CHILD_FINDINGS.clear()
    _INJECTED.clear()


def take_value_findings() -> "list[Finding]":
    """What the current item's values were found to carry, emptied as it is read."""
    found = list(_VALUE_FINDINGS)
    _VALUE_FINDINGS.clear()
    return found


@contextlib.contextmanager
def planted_values() -> Iterator[None]:
    """Judge values a control made inside this block: a marker it planted is refused there as
    the host's would be, and is not kept as one the item's own calls gave."""
    kept = list(_VALUE_FINDINGS)
    try:
        yield
    finally:
        _VALUE_FINDINGS[:] = kept


def add_child_findings(findings: "Iterable[Finding]") -> None:
    """Keep what a child process of the current item was found to carry, for its frame verdict.

    The child's ids are not this process's, so it is judged where it ran and
    only its findings arrive here, while an item runs (:func:`set_item_mark`).
    With no item running there is no verdict to deliver them to, so a finding
    then raises rather than being dropped: a capture held outside an item
    would lose a leak.
    """
    found = list(findings)
    if _ITEM_MARK[0] is None:
        assert not found, "a child carried otto's frame with no item running:\n" + "\n".join(
            f"  {finding.line}" for finding in found
        )
        return
    _CHILD_FINDINGS.extend(found)


def take_child_findings() -> "list[Finding]":
    """What the current item's child processes were found to carry, emptied as it is read."""
    found = list(_CHILD_FINDINGS)
    _CHILD_FINDINGS.clear()
    return found


def declare_injection(markers: SessionMarkers, *, places: "Sequence[str]" = PERSON_PLACES) -> None:
    """Say the current item's control injects frame text built from *markers*, and nothing else.

    The control's verdict then requires exactly this marker in each of
    *places* (by default every place a person reads in this process), and
    fails on any other marker of otto's anywhere.
    """
    _INJECTED[markers.prefix] = tuple(places)


def take_injections() -> "dict[str, tuple[str, ...]]":
    """The markers the current item declared it injects, each with its places, emptied as read."""
    injected = dict(_INJECTED)
    _INJECTED.clear()
    return injected


#: A line break and the indentation around it. A terminal, or Rich, wraps a
#: long line onto continuation lines; removing every break with its
#: indentation joins a wrapped marker back together. Frame markers hold no
#: whitespace, so the join cannot hide one.
_WRAP = re.compile(r"[ \t]*\r*\n[ \t]*|[ \t]*\r+[ \t]*")


def plain_text(text: str) -> str:
    """*text* as a terminal shows its characters: ANSI escapes removed, as Rich decodes them."""
    return Text.from_ansi(text).plain


def unwrapped(text: str) -> str:
    """*text* with every line break and carriage return removed, with the indentation around it."""
    return _WRAP.sub("", text)


def frame_hits(text: str, ids: "Iterable[str]") -> "list[tuple[str, str]]":
    """Every distinct marker of otto's in *text*, with its first quote, in the order they appear.

    A marker is ``__OTTO_<id>_`` for an id in *ids*, or one of the
    :data:`FIXED_TOKENS`; text that only resembles one is a command's own
    output. Each is quoted with :data:`_CONTEXT` characters either side.
    """
    candidates = [f"{OTTO_SENTINEL_PREFIX}{session_id}_" for session_id in ids]
    hits = []
    for marker in [*candidates, *FIXED_TOKENS]:
        at = text.find(marker)
        if at != -1:
            hits.append((at, marker, text[max(0, at - _CONTEXT) : at + len(marker) + _CONTEXT]))
    return [(marker, quote) for _, marker, quote in sorted(hits)]


_KIND = re.compile(r"[A-Z]*")
"""A marker's kind: the upper-case word after its prefix, empty where it has none."""


def _kind_after(text: str, at: int) -> str:
    """The upper-case word at *at* in *text*: a marker's kind, or empty where it has none."""
    found = _KIND.match(text, at)
    return "" if found is None else found.group(0)


def frame_kinds(text: str, ids: "Iterable[str]") -> "list[tuple[str, str, str]]":
    """Every distinct marker kind of otto's in *text*: ``(marker, kind, quote)``, in order.

    :func:`frame_hits` quotes the first occurrence of each marker; this
    quotes the first of each kind of it, so a BEGIN and an END of one
    session are two, and a known leak of one kind never stands in for the
    other.
    """
    candidates = [f"{OTTO_SENTINEL_PREFIX}{session_id}_" for session_id in ids]
    hits = {}
    for marker in [*candidates, *FIXED_TOKENS]:
        at = text.find(marker)
        while at != -1:
            word = _kind_after(text, at + len(marker))
            if (marker, word) not in hits:
                quote = text[max(0, at - _CONTEXT) : at + len(marker) + _CONTEXT]
                hits[(marker, word)] = (at, quote)
            at = text.find(marker, at + len(marker))
    ordered = sorted(hits.items(), key=lambda item: item[1][0])
    return [(marker, word, quote) for (marker, word), (_, quote) in ordered]


def frame_text(text: str, ids: "Iterable[str]") -> "str | None":
    """The first marker of :func:`frame_hits` in *text*, quoted with its context, or None."""
    hits = frame_hits(text, ids)
    return hits[0][1] if hits else None


#: Any CSI sequence (ECMA-48: ``ESC [``, parameter bytes ``0-?`` -- digits,
#: ``;`` and the private-mode ``?`` --, intermediates `` -/``, one final byte
#: ``@-~``). Removed before the echo comparison, so an echoed command line
#: with an escape inside it is still recognised as the echo.
_CSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")


def without_escapes(text: str) -> str:
    """*text* with every CSI sequence removed."""
    return _CSI.sub("", text)


#: Every CSI sequence EXCEPT cursor-forward (final byte ``C``): colour, erase
#: (``\x1b[K``, ``\x1b[J``), the other cursor moves, private modes
#: (``\x1b[?25l``). Cursor-forward alone passes because the help formatter's
#: ``\x1b[17C`` at the start of a continuation line is a byte the COMMAND
#: writes, and otto keeps it -- the recordings' README,
#: ``tests/unit/host/shell_transcripts/README.md``, class (b). It is the only
#: CSI any recorded command output carries; anything else in a value is the
#: session's (a prompt, a line editor's redraw), not the command's.
_SESSION_ESCAPE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-BD-~]")


def framing_leak(
    output: str,
    command: str,
    *,
    ids: "Iterable[str] | None" = None,
    read_back: "str | None" = None,
) -> "str | None":
    """What the session added to *command*'s output, or None if it added nothing.

    THE UNIVERSAL HALF OF THE FRAMING CONTRACT: it runs on every cell, in
    every venue, whatever the userland. The artifacts are otto's own
    scaffolding (``otto.host.command_frame`` builds ``__OTTO_<id>_BEGIN__``,
    the relay prints its :data:`FIXED_TOKENS`, and the Zephyr frame types a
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
    process began outside an item) or is one of the :data:`FIXED_TOKENS`. A
    status read-back counts only where the cell's frame types one
    (*read_back*, the vocabulary's
    :attr:`~tests.conformance._vocabulary.Vocabulary.status_read_back`), and
    only in its position: the last two lines are *read_back* then an
    integer. A command that prints ``__OTTO_`` text, the word ``retval`` or
    an integer of its own is output, and must come back exact.

    Returns the reason rather than a bool so the caller reports which artifact
    leaked instead of only that one did; :func:`value_findings` gives each one.
    """
    found = value_findings(output, command, ids=ids, read_back=read_back)
    return found[0].quote if found else None


def value_findings(
    output: str,
    command: str,
    *,
    ids: "Iterable[str] | None" = None,
    read_back: "str | None" = None,
) -> "list[Finding]":
    """Every artifact :func:`framing_leak` refuses in *output*, each a ``value`` finding.

    One finding per marker of otto's, then the first ANSI escape, the status
    read-back and the echo, in that order; empty when the value is clean.
    """
    if ids is None:
        # Without the watch no id is ever recorded, and every frame would pass.
        assert watching(), (
            "framing_leak(ids=None) needs watch_mints() installed in this process; "
            "without it no minted id is known and no frame can be seen"
        )
        ids = ids_since(_ITEM_MARK[0] or 0)
    found = [
        Finding("value", marker, f"an otto frame marker reached the caller: {quote!r}")
        for marker, quote in frame_hits(output, ids)
    ]
    escape = _SESSION_ESCAPE.search(output)
    if escape:
        found.append(
            Finding(
                "value",
                None,
                f"a raw ANSI escape ({escape.group()!r}) survived; only a cursor-forward "
                f"move is the command's own output",
            )
        )
    lines = [_CSI.sub("", raw_line).strip() for raw_line in output.splitlines()]
    if (
        read_back is not None
        and len(lines) >= 2
        and lines[-2] == read_back
        and _INTEGER_LINE.fullmatch(lines[-1])
    ):
        found.append(
            Finding(
                "value",
                None,
                f"the frame's `{read_back}` read-back leaked in as the last two lines of output",
            )
        )
    if command in lines:
        found.append(
            Finding("value", None, f"the session echoed the command line back ({command!r})")
        )
    return found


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
    assert_clean_output(
        output, f"{cell}: {what}", words.single_line_command, read_back=words.status_read_back
    )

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


_Value = TypeVar("_Value", CommandResult, ShellResult)
"""A value a contract reads: a command's, or an application shell's reply to a line."""


def clean(result: _Value, resolved: ResolvedCell, command: str) -> _Value:
    """*result*, once its output is shown to carry none of the session's frame.

    Every command value a contract reads passes through here, so a frame that
    reaches only the value -- under a log mode where no sink sees it -- is
    still refused. A dry run's result printed nothing (reading its output
    raises), so there is nothing to judge.

    What is found is kept for the item (:func:`take_value_findings`) before
    the assertion is raised, so the item's frame verdict fails it whatever
    the body's own outcome: an ``xfail`` for another reason does not absorb it.
    """
    return clean_labelled(
        result, cell_label(resolved), command, read_back=resolved.vocabulary.status_read_back
    )


def clean_labelled(
    result: _Value, label: str, command: str, *, read_back: "str | None" = None
) -> _Value:
    """:func:`clean` for a value read where no resolved cell is in scope; *label* names it.

    The one judging core: :func:`clean` and :func:`clean_each` call it.
    *read_back* is the cell's status read-back, where its frame types one
    (:func:`framing_leak`).
    """
    leak = _judged(result, label, command, read_back=read_back, record=True)
    assert leak is None, leak
    return result


def _judged(
    result: "CommandResult | ShellResult",
    label: str,
    command: str,
    *,
    read_back: "str | None",
    record: bool,
) -> "str | None":
    """Why *result* is refused, as an assertion message, or None; *record* keeps the findings.

    Findings are kept only while an item runs (:func:`set_item_mark`).
    """
    if isinstance(result, NotRunResult):
        return None
    return _judged_output(result.output, label, command, read_back=read_back, record=record)


def _judged_output(
    output: str, label: str, command: str, *, read_back: "str | None", record: bool
) -> "str | None":
    """:func:`_judged` for a value's output text, read where only the text is in hand."""
    found = value_findings(output, command, read_back=read_back)
    if not found:
        return None
    if record and _ITEM_MARK[0] is not None:
        _VALUE_FINDINGS.extend(
            dataclasses.replace(finding, quote=f"{label}: `{command}` -- {finding.quote}")
            for finding in found
        )
    return f"{label}: `{command}` -- {found[0].quote} -- {output!r}"


def assert_clean_output(output: str, label: str, command: str, *, read_back: "str | None") -> None:
    """*output*, a value's text, carries none of the session's frame; kept for the item as
    :func:`clean` keeps what it finds."""
    leak = _judged_output(output, label, command, read_back=read_back, record=True)
    assert leak is None, leak


def refusal_of(result: CommandResult, resolved: ResolvedCell, command: str) -> "str | None":
    """Why :func:`clean` would refuse *result*, keeping nothing for the item.

    For a value a control built with frame text spliced in on purpose
    (:func:`polluted`): its refusal is the control's own assertion, not a
    leak of the item.
    """
    return _judged(
        result,
        cell_label(resolved),
        command,
        read_back=resolved.vocabulary.status_read_back,
        record=False,
    )


def clean_each(results: Results, resolved: ResolvedCell, commands: "Sequence[str]") -> Results:
    """*results*, once each entry has passed :func:`clean` against the command issued for it.

    *commands* is the list the caller issued, not the product's record of it,
    so the echo check compares against what the test sent. Only the entries
    that came back are judged, by position; how many came back is the
    sequence contract's own question.
    """
    label = cell_label(resolved)
    read_back = resolved.vocabulary.status_read_back
    for index, result in enumerate(results):
        clean_labelled(result, label, commands[index], read_back=read_back)
    return results


def polluted(result: CommandResult, ids: "Iterable[str]") -> CommandResult:
    """A copy of *result* whose output has a minted BEGIN line inserted after its first line.

    The real scaffolding, spliced in after parsing, for a control to prove
    :func:`clean` refuses it (:func:`refusal_of`).
    """
    minted = sorted(ids)
    assert minted, "polluted() needs a minted id to build the real scaffolding from"
    session_id = minted[0]
    begin = f"{OTTO_SENTINEL_PREFIX}{session_id}_BEGIN__"
    head, sep, tail = result.output.partition("\n")
    output = f"{head}\n{begin}{sep}{tail}" if sep else f"{head}\n{begin}"
    return dataclasses.replace(result, output=output)


async def remove_keeping_value(
    host: BaseHost,
    command: str,
    removals: "list[tuple[CommandResult, str]]",
    *,
    on_run: bool = False,
    sudo: bool = False,
) -> None:
    """Issue a cleanup *command* and keep its value for :func:`judge_removals`.

    Called from a ``finally``, so it never raises for what the value holds:
    raising there would replace the failure already on its way out, and
    stop a loop of removals with files still on the shared bed. What the
    value carries is kept for the item at once (:func:`take_value_findings`),
    so a leak in a cleanup fails the item even when the body raised before
    :func:`judge_removals` was reached. Through ``exec`` by default; *on_run*
    sends it on the ``run`` session the body already holds, so a cleanup
    opens no session of its own. With *sudo* it is issued elevated, for a
    file only root may remove.
    """
    elevated = {"sudo": True} if sudo else {}
    if on_run:
        result = (await host.run(command, **elevated)).only  # value judged by judge_removals
    else:
        result = await host.exec(command, **elevated)  # value judged by judge_removals
    _judged(result, "a cleanup", command, read_back=None, record=True)
    removals.append((result, command))


def judge_removals(removals: "list[tuple[CommandResult, str]]", label: str) -> None:
    """Refuse a kept cleanup value, once the body it followed has passed.

    Its findings were kept for the item when it was issued
    (:func:`remove_keeping_value`), so nothing is kept twice.
    """
    for result, command in removals:
        leak = _judged(result, label, command, read_back=None, record=False)
        assert leak is None, leak
