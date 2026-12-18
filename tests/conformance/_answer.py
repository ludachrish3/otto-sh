"""The decisions the answer contracts share: their cells, the forms a cell runs, the follow-up.

A command's answer does not depend on how files move, so on the bed the
answer contracts collapse the transfer axis: one cell per host and term
(:func:`~tests.conformance._entry.project`), which still reaches every host
over every term it offers.

A form is a way a call reaches the shell: ``run``, ``exec`` (the next
``exec`` on the host) and a named ``session``. :func:`forms_of` is the one
place that decides which forms an item on a cell runs, and so which parts
it has; the items and their expected failures both read it.
"""

import contextlib
import functools
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Sequence
from contextlib import AbstractAsyncContextManager
from typing import Any

from otto.host.host import BaseHost
from otto.result import CommandResult, ShellResult
from otto.testing import OutputCase
from tests.conformance import conftest as _conformance_conftest
from tests.conformance._console_safety import opens_a_single_client_console
from tests.conformance._entry import EXEC, RUN, entries_of, issued, project, setup_also_runs
from tests.conformance._framing import PERSON_PLACES, clean, frame_hits, without_escapes
from tests.conformance._halves import InstrumentError
from tests.conformance._mints import ids_since
from tests.conformance._options import fresh_token
from tests.conformance._output_cases import planted_case
from tests.conformance._parts import Parts
from tests.conformance._resolved import ResolvedCell
from tests.conformance._sample import cell_label
from tests.conformance._venue import BED, current_venue

SESSION = "session"
"""The form of a call on a named session the item opens."""

SESSION_NAME = "otto-cf-answer"
"""The name of the named session an answer contract opens."""


def answer_domain(space: "Sequence[ResolvedCell]", venue: str = BED) -> "frozenset[str]":
    """The labels of the cells of *space* an answer contract runs on.

    On the bed, one per host and term. The hermetic venue keeps every cell:
    it has eight, and a sampled draw of two must still meet each module's
    domain, which one cell per host and term could miss.
    """
    kept = project(list(space)) if venue == BED else space
    return frozenset(cell_label(resolved) for resolved in kept)


@functools.cache
def _venue_domain() -> "frozenset[str]":
    return answer_domain(_conformance_conftest.venue_space(), current_venue())


def in_answer_domain(resolved: ResolvedCell) -> bool:
    """Whether *resolved* is in the answer domain of the venue's whole space."""
    return cell_label(resolved) in _venue_domain()


def forms_of(resolved: ResolvedCell, *, stateful: bool) -> "tuple[str, ...]":
    """The forms an item on *resolved* runs, in order.

    ``run``, then ``exec`` where the cell is reached by it
    (:func:`~tests.conformance._entry.entries_of`) and the stimulus keeps no
    shell state (*stateful* False: ``exec`` keeps none), then a named
    session where the host may take a second client.
    """
    forms = [RUN]
    if not stateful and EXEC in entries_of(resolved):
        forms.append(EXEC)
    if not opens_a_single_client_console(resolved):
        forms.append(SESSION)
    return tuple(forms)


Call = Callable[..., Awaitable[CommandResult]]
"""A form's call: a command and the call's keywords in, the command's value out."""


@contextlib.asynccontextmanager
async def calls_on(host: BaseHost, form: str) -> AsyncIterator[Call]:
    """The call of *form* on *host*: ``run``, ``exec``, or ``run`` on a named session it opens.

    The value comes back unjudged; the item judges it in the part it belongs to.
    """
    if form == SESSION:
        async with host.open_session(SESSION_NAME) as session:

            async def on_session(command: str, **kwargs: Any) -> CommandResult:
                done = await session.run(command, **kwargs)  # value judged by assert_own_answer
                return done.only

            yield on_session
        return

    async def on_host(command: str, **kwargs: Any) -> CommandResult:
        return await issued(host, form, command, **kwargs)  # value judged by assert_own_answer

    yield on_host


def follow_up(resolved: ResolvedCell, token: str) -> OutputCase:
    """The follow-up call for *token*: the vocabulary's distinct answer, with its value and code."""
    return planted_case(resolved.vocabulary, token)


def assert_own_value(
    result: "CommandResult | ShellResult", *, case: OutputCase, label: str
) -> None:
    """*result*'s value is exactly *case*'s."""
    assert result.output == case.value, (
        f"{label}: `{case.command}` answered {result.output!r}, not its own {case.value!r}"
    )


def assert_own_answer(
    result: "CommandResult | ShellResult", *, resolved: ResolvedCell, case: OutputCase, label: str
) -> None:
    """*result* carries no frame, and is *case*'s exact value and, for a command, its exit code."""
    clean(result, resolved, case.command)
    assert_own_value(result, case=case, label=label)
    if isinstance(result, CommandResult):
        assert result.retcode == case.retcode, (
            f"{label}: `{case.command}` exited {result.retcode}, not {case.retcode}"
        )


def lines_of(text: str) -> "list[str]":
    """*text*'s lines, each without the carriage returns a terminal ends it with."""
    return [line.rstrip("\r") for line in text.split("\n")]


LEAK_PLACES = (*PERSON_PLACES, "record", "output record")
"""Where a traced shell's frame leak is found: the logs a person reads and the records behind
them. Never ``value``: a frame in a value is refused by :func:`clean` whatever is known."""

SETUP = "setup"
"""The part of a traced item that judges the stimulus itself."""

Asked = tuple[OutputCase, CommandResult]
"""One call of a traced form: the follow-up it issued and the value that came back."""

CALLS = 4
"""The calls a traced item asks per form."""

TRACED_CODES = (3, 0, 5, 7)
"""The exit code of each traced call in turn: distinct, so a code is right only for its own call."""


def traced_case(resolved: ResolvedCell, token: str, index: int) -> OutputCase:
    """The *index*-th traced call for *token*: its answer, and an exit code no neighbour has."""
    template = resolved.vocabulary.coded_answer_template
    if template is None:
        raise InstrumentError(f"{cell_label(resolved)} has no command that sets its own code")
    code = TRACED_CODES[index % len(TRACED_CODES)]
    return OutputCase(
        id=f"traced {token}",
        command=template.format(token=token, code=code),
        writes=f"{token}\n".encode(),
        retcode=code,
    )


def completed(got: CommandResult) -> bool:
    """Whether *got* did not run out of time.

    A plain result the frame read as never run (rc -1, not timed out) is
    completed: its record arrived, which is a traced shell's known break.
    """
    return not got.timed_out


def assert_codes(calls: "Sequence[Asked]", label: str) -> None:
    """Every call exited with its own command's code."""
    wrong = [
        f"call {index}: `{case.command}` exited {got.retcode}, not {case.retcode}"
        for index, (case, got) in enumerate(calls, 1)
        if got.retcode != case.retcode
    ]
    assert not wrong, f"{label}: {'; '.join(wrong)}"


def assert_answers(calls: "Sequence[Asked]", label: str) -> None:
    """Each call's own answer is a line of its value, and no other call's answer is in it.

    The value is not compared whole: trace lines the shell was asked for are
    not ruled part of it or not.
    """
    wrong = []
    for index, (case, got) in enumerate(calls, 1):
        if case.value not in lines_of(got.output):
            wrong.append(f"call {index}: {got.output!r} has no line {case.value!r}")
        others = [
            other.value for other, _ in calls if other is not case and other.value in got.output
        ]
        if others:
            wrong.append(f"call {index}: {got.output!r} holds the answers of {others}")
    assert not wrong, f"{label}: {'; '.join(wrong)}"


def _frame_refusal(got: CommandResult, resolved: ResolvedCell, command: str) -> "str | None":
    """Why :func:`clean` refuses *got*, kept for the item as ``clean`` keeps it; ``None`` if not."""
    try:
        clean(got, resolved, command)
    except AssertionError as leak:
        return str(leak)
    return None


def assert_frame_free(calls: "Sequence[Asked]", resolved: ResolvedCell) -> None:
    """No call's value carries otto's frame; every value is judged, not only the first."""
    refused = [
        found
        for case, got in calls
        if (found := _frame_refusal(got, resolved, case.command)) is not None
    ]
    assert not refused, "\n".join(refused)


def judge_traced(
    calls: "Sequence[Asked]", *, resolved: ResolvedCell, form: str, parts: Parts, label: str
) -> None:
    """Judge a traced form's calls in its aggregate parts, whatever each call gave.

    A call that did not complete fails ``<form>-completed`` and is judged
    for nothing else: no known break is a call running out of time.
    """
    unfinished = [(case, got) for case, got in calls if not completed(got)]
    finished = [(case, got) for case, got in calls if completed(got)]
    with parts.part(f"{form}-completed"):
        assert not unfinished, f"{label}: " + "; ".join(
            f"`{case.command}` did not complete: {got.output!r}" for case, got in unfinished
        )
    with parts.part(f"{form}-codes"):
        assert_codes(finished, label)
    with parts.part(f"{form}-answers"):
        assert_answers(finished, label)
    with parts.part(f"{form}-frame"):
        assert_frame_free(calls, resolved)


def traced_parts(resolved: ResolvedCell) -> "tuple[str, ...]":
    """The parts a traced item fails on *resolved* when every form lags: its codes and answers."""
    return tuple(
        f"{form}-{kind}"
        for form in forms_of(resolved, stateful=True)
        for kind in ("codes", "answers")
    )


async def ask_follow_ups(call: Call, resolved: ResolvedCell, times: int) -> "list[Asked]":
    """Issue *times* traced calls through *call*, each whatever the earlier ones gave."""
    asked = []
    for index in range(times):
        case = traced_case(resolved, fresh_token(), index)
        asked.append((case, await call(case.command)))
    return asked


def traced_opener(resolved: ResolvedCell) -> "Callable[[], AbstractAsyncContextManager[BaseHost]]":
    """An opener of *resolved*'s hooked host whose setup hook also turns the shell's trace on."""
    words = resolved.vocabulary
    if resolved.open_shell_host is None or words.trace_on_command is None:
        raise InstrumentError(f"{cell_label(resolved)} has no hook or no trace to open it with")
    opener = resolved.open_shell_host
    command = words.trace_on_command

    @contextlib.asynccontextmanager
    async def opened_traced() -> AsyncIterator[BaseHost]:
        with setup_also_runs(command):
            async with opener() as host:
                yield host

    return opened_traced


def _prompt_ends(pattern: "re.Pattern[str]", text: str) -> bool:
    """Whether *text* ends at the shell's prompt."""
    return pattern.search(text) is not None


def _answer_at(text: str, answer: str) -> "int | None":
    """Where in *text* the line that is *answer* alone starts, escapes aside; None if none is."""
    at = 0
    for line in text.split("\n"):
        if without_escapes(line).strip() == answer:
            return at
        at += len(line) + 1
    return None


def round_frame(text: str) -> "list[tuple[str, str]]":
    """The markers of otto's frame in *text*, one round's terminal text."""
    return frame_hits(text, ids_since(0))


def assert_own_round(
    text: str,
    *,
    pattern: "re.Pattern[str]",
    answer: str,
    earlier: "Sequence[str]",
    label: str,
) -> None:
    """*text*, one ``expect`` after a ``send``, is the round's own: up to its own prompt.

    Its own answer is a line alone (so the echo of the command, which holds
    the token inside its text, cannot stand for it), no earlier round's
    answer is a line, it ends at a prompt, and no prompt comes before its
    answer. The text is the terminal's, prompt and escapes included; the
    frame is judged apart (:func:`round_frame`).
    """
    at = _answer_at(text, answer)
    assert at is not None, f"{label}: the round of {answer!r} read {text!r}, without its line"
    held = [one for one in earlier if _answer_at(text, one) is not None]
    assert not held, f"{label}: the round of {answer!r} read {text!r}, holding earlier {held}"
    assert _prompt_ends(pattern, text), f"{label}: the round of {answer!r} read {text!r}"
    before = text[:at]
    assert not any(_prompt_ends(pattern, before[:end]) for end in range(len(before) + 1)), (
        f"{label}: the round of {answer!r} read {text!r}, a prompt before its answer"
    )


COMPOSITION_ERROR = "cannot refer to an open group"
"""What :mod:`re` says when otto's composed ``expects`` pattern breaks a numbered backreference."""


@contextlib.contextmanager
def composition_refused() -> Iterator[None]:
    """Turn the known composition error of an ``expects`` pattern into a failed assertion.

    Only that :class:`re.error`: any other propagates, so a pattern of the
    instrument's own that does not compile is never read as the product's.
    """
    try:
        yield
    except re.error as refused:
        if not str(refused).startswith(COMPOSITION_ERROR):
            raise
        raise AssertionError(f"expects pattern refused: {refused}") from refused


def expects_forms(resolved: ResolvedCell) -> "tuple[str, ...]":
    """The forms an ``expects`` item runs: those of :func:`forms_of` a command reaches directly."""
    return tuple(form for form in forms_of(resolved, stateful=False) if form != SESSION)


def assert_answered_once(got: CommandResult, *, answer: str, command: str, label: str) -> None:
    """*got* completed, read exactly *answer* at its first read, and nothing at its second."""
    assert completed(got), f"{label}: `{command}` did not complete: {got.output!r}"
    lines = lines_of(got.output)
    assert f"r1:{answer}" in lines, f"{label}: `{command}` read {got.output!r} at first"
    assert f"r2:{answer}" not in lines, f"{label}: `{command}` was answered twice: {got.output!r}"
    assert "r2:" in lines, f"{label}: `{command}` read {got.output!r}, not an empty second read"
