"""The answer contracts' judges, with no host: each must pass its own answer and refuse another."""

import contextlib
import re

import pytest

from otto.host._pty_relay import PID_MARK
from otto.host.command_frame import SessionMarkers
from otto.result import CommandResult, ShellResult, Status
from tests._fixtures.profiles import Cell
from tests.conformance._answer import (
    CALLS,
    Asked,
    assert_answered_once,
    assert_frame_free,
    assert_own_answer,
    assert_own_round,
    composition_refused,
    follow_up,
    judge_traced,
    traced_case,
    traced_parts,
)
from tests.conformance._framing import polluted
from tests.conformance._halves import refuses
from tests.conformance._identity import timed_out_line
from tests.conformance._mints import ids_since, mint_mark, watch_mints
from tests.conformance._parts import Parts, PartsFailed
from tests.conformance._resolved import ResolvedCell
from tests.conformance._sinks import KnownLeak, findings_in
from tests.conformance._vocabulary import POSIX, ZEPHYR_SHELLS, Vocabulary

pytestmark = pytest.mark.interpreter_agnostic

# The framing check every judge calls counts a marker only when its id was
# minted, so the mints are watched here as the conformance conftest does.
watch_mints()

_ZEPHYR = next(iter(ZEPHYR_SHELLS.values()))


def _cell(words: Vocabulary = POSIX) -> ResolvedCell:
    return ResolvedCell(
        cell=Cell("fake", "ssh", "scp"),
        kind="fake",
        open_host=None,  # type: ignore[arg-type]
        remote_scratch=None,
        vocabulary=words,
        family="unix",
    )


def _result(output: str, retcode: int = 0, command: str = "c") -> CommandResult:
    status = Status.Success if retcode == 0 else Status.Failed
    return CommandResult(status=status, output=output, command=command, retcode=retcode)


@pytest.mark.asyncio
async def test_refuses_takes_a_plain_judge_and_an_awaitable_one():
    def plain_refusing() -> None:
        raise AssertionError("no")

    def plain_passing() -> None:
        return None

    async def awaited_refusing() -> None:
        raise AssertionError("no")

    assert await refuses(plain_refusing)
    assert not await refuses(plain_passing)
    assert await refuses(awaited_refusing)


@pytest.mark.parametrize("words", [POSIX, _ZEPHYR], ids=["posix", "zephyr"])
def test_the_own_answer_judge_passes_its_own_and_refuses_another(words):
    resolved = _cell(words)
    mine = follow_up(resolved, "otto-cf-0001")
    other = follow_up(resolved, "otto-cf-0002")
    got = _result(mine.value, mine.retcode, mine.command)
    assert_own_answer(got, resolved=resolved, case=mine, label="l")
    with pytest.raises(AssertionError, match="not its own"):
        assert_own_answer(got, resolved=resolved, case=other, label="l")
    wrong_code = _result(mine.value, mine.retcode + 1, mine.command)
    with pytest.raises(AssertionError, match="exited"):
        assert_own_answer(wrong_code, resolved=resolved, case=mine, label="l")


def test_the_own_answer_judge_refuses_an_earlier_answer_left_on_the_line():
    resolved = _cell()
    mine = follow_up(resolved, "otto-cf-0002")
    got = _result(f"otto-cf-0001\n{mine.value}", 0, mine.command)
    with pytest.raises(AssertionError, match="not its own"):
        assert_own_answer(got, resolved=resolved, case=mine, label="l")


#: A call that never ran, as the bed returned it after ``set -x``: rc -1, failed, not timed out.
_NEVER_RAN = "the command never ran: its end record arrived with no BEGIN marker before it"


def _traced(token: str) -> str:
    return f"+ printf '%s\\n' {token}\n{token}\n+ echo "


def _calls(
    answers: "list[int | None]",
    codes: "list[int] | None" = None,
    *,
    timed_out: bool = False,
) -> "list[Asked]":
    """Traced calls, each answered with the traced answer and code of the call at that index.

    ``None`` is a call that never ran, as measured. *codes* overrides each
    call's code; *timed_out* makes every call one that ran out of time.
    """
    resolved = _cell()
    cases = [traced_case(resolved, f"otto-cf-{index:04d}", index) for index in range(len(answers))]
    calls = []
    for index, (case, answered) in enumerate(zip(cases, answers, strict=True)):
        if timed_out:
            got = CommandResult(
                status=Status.Error,
                output=timed_out_line(20.0),
                command=case.command,
                retcode=-1,
                timed_out=True,
            )
        elif answered is None:
            got = _result(_NEVER_RAN, -1, case.command)
        else:
            code = cases[answered].retcode if codes is None else codes[index]
            got = _result(_traced(cases[answered].value), code, case.command)
        calls.append((case, got))
    return calls


def _failed(calls: "list[Asked]") -> "frozenset[str]":
    parts = Parts("l")
    judge_traced(calls, resolved=_cell(), form="run", parts=parts, label="l")
    try:
        parts.finish()
    except PartsFailed as failure:
        return type(failure).parts
    return frozenset()


def _own_codes(count: int) -> "list[int]":
    return [traced_case(_cell(), "t", index).retcode for index in range(count)]


@pytest.mark.parametrize(
    ("answers", "codes", "failed"),
    [
        ([0, 1, 2, 3], None, set()),
        ([None, 0, None, 1], None, {"run-codes", "run-answers"}),
        ([0, None, 1, None], None, {"run-codes", "run-answers"}),
        ([0, 0, 1, 2], None, {"run-codes", "run-answers"}),
        ([0, 0, 1, 2], _own_codes(4), {"run-answers"}),
        ([0, 1, 2, 3], [*_own_codes(3), 9], {"run-codes"}),
        ([0, 1, 2, 3], [*_own_codes(4)[1:], _own_codes(1)[0]], {"run-codes"}),
        ([None, 0], None, {"run-codes", "run-answers"}),
        ([0, 1, 2, 3, 4, 5], None, set()),
    ],
    ids=[
        "each its own",
        "alternating, as measured after set -x",
        "first clean then alternating, as measured at open",
        "a lag growing, each carrying its neighbour's code",
        "a partial fix: codes right, answers wrong",
        "one wrong code alone",
        "each call handed its neighbour's code",
        "a shorter sequence",
        "a longer sequence",
    ],
)
def test_the_traced_judges_fail_as_the_aggregate_parts(answers, codes, failed):
    assert _failed(_calls(answers, codes)) == frozenset(failed)


def test_the_traced_calls_have_distinct_codes_zero_among_them():
    codes = _own_codes(CALLS)
    assert len(set(codes)) == CALLS
    assert 0 in codes
    assert any(code != 0 for code in codes)


def test_calls_that_ran_out_of_time_are_not_the_known_lag():
    """Every call timed out: a part of its own, in no expected set, and not codes or answers."""
    assert _failed(_calls([0, 1, 2, 3], timed_out=True)) == {"run-completed"}
    assert "run-completed" not in traced_parts(_cell())


def test_the_frame_judge_reads_every_value_not_only_the_first():
    mark = mint_mark()
    SessionMarkers.for_session(session_id="a1b2c3d4e5f6")
    (first, got), (second, later) = _calls([0, 1])
    dirty = polluted(later, ids_since(mark))
    with pytest.raises(AssertionError):
        assert_frame_free([(first, got), (second, dirty)], _cell())


def test_the_traced_parts_follow_the_forms_a_cell_runs():
    assert traced_parts(_cell()) == (
        "run-codes",
        "run-answers",
        "session-codes",
        "session-answers",
    )


_P = "vagrant@test1:~$ "
_ROUND_PATTERN = re.compile(POSIX.shell_prompt_pattern or "")

#: The rounds the bed's four measured classes read (n1, n2, n3; P the prompt), by class.
MEASURED_ROUNDS = {
    "one round behind": [_P, f"n1\r\n{_P}", f"n2\r\n{_P}"],
    "catches up in round 2": [_P, f"n1\r\n{_P}n2\r\n{_P}", f"n3\r\n{_P}"],
    "catches up in round 3": [_P, f"n1\r\n{_P}", f"n2\r\n{_P}n3\r\n{_P}"],
    "catches up in round 1": [f"{_P}n1\r\n{_P}", f"n2\r\n{_P}", f"n3\r\n{_P}"],
}

#: Which rounds of each class fail the round judge, as the bed's findings read them.
MEASURED_FAILED_ROUNDS = {
    "one round behind": [1, 2, 3],
    "catches up in round 2": [1, 2],
    "catches up in round 3": [1, 2, 3],
    "catches up in round 1": [1],
}


def _round_refused(text: str, number: int) -> bool:
    tokens = ["n1", "n2", "n3"]
    return _refused_round(text, answer=tokens[number - 1], earlier=tokens[: number - 1])


def _refused_round(
    text: str, *, answer: str, earlier: "list[str]", pattern: "re.Pattern[str]" = _ROUND_PATTERN
) -> bool:
    try:
        assert_own_round(text, pattern=pattern, answer=answer, earlier=earlier, label="l")
    except AssertionError:
        return True
    return False


@pytest.mark.parametrize("measured", sorted(MEASURED_ROUNDS))
def test_the_round_judge_fails_each_measured_class_where_the_bed_did(measured):
    rounds = MEASURED_ROUNDS[measured]
    refused = [number for number in (1, 2, 3) if _round_refused(rounds[number - 1], number)]
    assert refused == MEASURED_FAILED_ROUNDS[measured]


def test_the_round_judge_passes_each_round_its_own():
    rounds = [f"n1\r\n{_P}", f"n2\r\n{_P}", f"\x1b[?2004l\r\r\nn3\r\n\x1b[?2004h{_P}"]
    assert [_round_refused(text, number) for number, text in enumerate(rounds, 1)] == [
        False,
        False,
        False,
    ]


def test_a_round_that_does_not_end_at_a_prompt_is_refused():
    assert _round_refused("n1\r\n", 1)


def test_an_echo_then_a_prompt_with_no_answer_line_is_refused():
    echo = f"printf '%s\\n' n1\r\n{_P}"
    assert _round_refused(echo, 1)


_ZEPHYR_PATTERN = re.compile(_ZEPHYR.shell_prompt_pattern or "")
_ZEPHYR_PROMPT = "\x1b[m\x1b[1;32muart:~$ \x1b[m"


def test_a_zephyr_round_needs_the_rejected_command_line_not_its_echo():
    answer = "n1: command not found"
    own = f"n1\r\n\x1b[1;31m{answer}\r\n{_ZEPHYR_PROMPT}"
    echo_only = f"n1\r\n{_ZEPHYR_PROMPT}"
    assert not _refused_round(own, answer=answer, earlier=[], pattern=_ZEPHYR_PATTERN)
    assert _refused_round(echo_only, answer=answer, earlier=[], pattern=_ZEPHYR_PATTERN)


def _rounds_module(monkeypatch, reads: "list[str | None]"):
    """The rounds item over a host whose ``expect`` answers *reads* in turn, ``{}`` the token.

    ``None`` is an ``expect`` that never sees the prompt.
    """
    from tests.conformance import test_answer_expect_contract as module

    answers = iter(reads)
    sent: "list[str]" = []

    class _Host:
        async def send(self, text: str) -> None:
            sent.append(text.rsplit(maxsplit=1)[-1])

        async def expect(self, pattern, timeout=None) -> str:
            read = next(answers)
            if read is None:
                raise TimeoutError
            return read.format(sent[-1])

    @contextlib.asynccontextmanager
    async def opened(resolved):
        yield _Host()

    monkeypatch.setattr(module, "opened", opened)
    return module


async def _rounds_failed(monkeypatch, reads: "list[str | None]") -> "frozenset[str]":
    module = _rounds_module(monkeypatch, reads)
    try:
        await module.test_each_expect_returns_its_own_round(_cell(), lambda note: None)
    except PartsFailed as failure:
        return type(failure).parts
    return frozenset()


@pytest.mark.asyncio
async def test_a_failed_second_round_is_not_read_as_the_first(monkeypatch):
    """Round 1 passing and round 2 failing fails as round 2, not as the known round-1 break."""
    reads = [f"{{}}\r\n{_P}", _P, f"{{}}\r\n{_P}"]
    assert await _rounds_failed(monkeypatch, reads) == {"round-2"}


@pytest.mark.asyncio
async def test_a_prompt_that_never_comes_is_not_the_known_round_one_break(monkeypatch):
    assert await _rounds_failed(monkeypatch, [None]) == {"round-1-prompt"}


@pytest.mark.asyncio
async def test_a_frame_marker_in_a_round_is_not_the_known_round_one_break(monkeypatch):
    begin = SessionMarkers.for_session(session_id="b1b2b3b4b5b6").begin
    reads = [f"{begin}\r\n{{}}\r\n{_P}", f"{{}}\r\n{_P}", f"{{}}\r\n{_P}"]
    assert await _rounds_failed(monkeypatch, reads) == {"round-1-frame"}


def test_only_the_measured_composition_error_is_read_as_a_failure():
    with pytest.raises(AssertionError, match="expects pattern refused"), composition_refused():
        raise re.error("cannot refer to an open group", r"(a)\1", 19)
    with pytest.raises(re.error), composition_refused():
        raise re.error("missing ), unterminated subpattern", "(a", 0)


def test_the_once_judge_takes_one_answer_and_refuses_two():
    once = _result("aa\nr1:X\nr2:")
    twice = _result("aa\nr1:X\naa\nr2:X")
    assert_answered_once(once, answer="X", command="c", label="l")
    with pytest.raises(AssertionError, match="answered twice"):
        assert_answered_once(twice, answer="X", command="c", label="l")
    with pytest.raises(AssertionError, match="at first"):
        assert_answered_once(_result("aa\nr1:\nr2:"), answer="X", command="c", label="l")


def test_the_once_judge_requires_the_call_to_complete_and_the_second_read_empty():
    late = CommandResult(
        status=Status.Error, output="aa\nr1:X", command="c", retcode=-1, timed_out=True
    )
    with pytest.raises(AssertionError, match="did not complete"):
        assert_answered_once(late, answer="X", command="c", label="l")
    with pytest.raises(AssertionError, match="second read"):
        assert_answered_once(_result("aa\nr1:X\nr2:unexpected"), answer="X", command="c", label="l")
    with pytest.raises(AssertionError, match="second read"):
        assert_answered_once(_result("aa\nr1:X"), answer="X", command="c", label="l")


def test_an_application_shell_reply_is_judged_by_its_value_alone():
    resolved = _cell()
    mine = follow_up(resolved, "otto-cf-0003")
    reply = ShellResult(status=Status.Success, output=mine.value, command=mine.command)
    assert_own_answer(reply, resolved=resolved, case=mine, label="l")


_PRIOR_ITEM = "test_a_prior_set_x_leaves_each_answer_its_own"
_AT_OPEN_ITEM = "test_a_shell_traced_at_open_leaves_each_answer_its_own"


def _known_leaks() -> "list[KnownLeak]":
    from tests.conformance import test_answer_traced_at_open_contract as at_open
    from tests.conformance import test_answer_traced_contract as prior

    leaks = [
        prior.expected_frame_leak(_cell(), _PRIOR_ITEM),
        at_open.expected_frame_leak(_cell(), _AT_OPEN_ITEM),
    ]
    assert all(leak is not None for leak in leaks)
    return leaks  # type: ignore[return-value]


@pytest.mark.parametrize("place", ["console", "record otto.host.session WARNING"])
def test_an_end_beside_a_begin_of_one_session_is_not_the_known_leak(place):
    markers = SessionMarkers.for_session(session_id="c1c2c3c4c5c6")
    text = f"a {markers.begin} b {markers.end_prefix}0__ c"
    found = findings_in(place, text, {"c1c2c3c4c5c6"})
    for leak in _known_leaks():
        assert not all(leak.covers(finding) for finding in found), leak.reason


@pytest.mark.parametrize("place", ["console", "record otto.host.session WARNING"])
def test_the_known_leaks_still_cover_their_own_markers(place):
    markers = SessionMarkers.for_session(session_id="d1d2d3d4d5d6")
    prior, at_open = _known_leaks()
    begin = findings_in(place, f"a {markers.begin} b", {"d1d2d3d4d5d6"})
    both = findings_in(place, f"a {markers.ready} b {markers.begin} c", {"d1d2d3d4d5d6"})
    assert begin
    assert all(prior.covers(finding) for finding in begin)
    assert len(both) == 2
    assert all(at_open.covers(finding) for finding in both)
    assert not all(prior.covers(finding) for finding in both)


@pytest.mark.parametrize("place", ["console", "record otto.host.session WARNING"])
@pytest.mark.parametrize(
    "neighbour",
    [lambda markers: f"{PID_MARK.strip()} 123", lambda markers: f"{markers.prefix} x"],
    ids=["the relay token", "a bare session prefix"],
)
def test_a_marker_without_a_kind_never_hides_behind_a_known_begin(place, neighbour):
    markers = SessionMarkers.for_session(session_id="e1e2e3e4e5e6")
    text = f"a {markers.begin} b {neighbour(markers)} c"
    found = findings_in(place, text, {"e1e2e3e4e5e6"})
    for leak in _known_leaks():
        assert not all(leak.covers(finding) for finding in found), leak.reason
