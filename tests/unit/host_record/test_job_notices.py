"""No job-control notice reaches a command's value, wherever the shell prints it.

A double row, not a bed one: when a background job's notice reaches the
terminal is timing no guest can be made to repeat. The ssh double's shell
runs ``sleep 0 & wait``, then a follow-up, through the real ``UnixHost.run``,
and prints the job's notice, in bash's or ksh's words, at one stated place
around otto's frame:

* ``after-job-end``: right after the job's END record;
* ``before-follow-up-begin``: after the prompt the job left, before the
  follow-up's BEGIN record;
* ``inside-job-frame``: inside the job's own frame, before its END record;
* ``inside-follow-up-frame``: inside the follow-up's frame, before its output.

Each placement is read two ways: the notice arriving in one read with a
frame record, and split from them, each cut read ending exactly at one of
the notice's two edges. The double records every read it delivered and the
offsets of each call's BEGIN and END records, and before any value is
judged :func:`assert_delivered` proves the notice was delivered once, at its
stated place against the frame it belongs to, in the stated reads. The two
placements inside a frame are the ones the issue names; each is a strict
expected failure bounded by :class:`NoticeInValue`, which only the notice
judge raises, so a harness fault, a wrong value or a wrong exit code is never
absorbed. Every other assertion runs whatever the notice judge finds.

The control hands the notice judge planted values, so it does not depend on
the defect: a value holding a notice must be refused, a clean one accepted.
A second control hands the delivery check a notice missing, placed in the
other call's frame, and reads not cut at it: each must be refused.
"""

import dataclasses
import itertools
import re

import pytest

from otto.result import CommandResult

from . import _shell
from ._install import installed
from ._ledger import Ledger
from ._record import Recorder
from ._shell import Script, load_scripts
from .scenarios_ssh import build_host, build_world

NOTICE = re.compile(r"^\[\d+\][ +-]*(\d+|Done)", re.MULTILINE)
"""A job-control notice at the start of a line: ``[1] 123``, ``[1]+  Done`` and ksh's form."""

NOTICES = {
    "bash": "[1] 4242\n[1]+  Done                    sleep 0\n",
    "ksh": "[1] 4242\n[1]     + Done                 sleep 0\n",
}
"""What each shell prints for the job, as it prints it."""

JOB = "sleep 0 & wait"
TOKEN = "otto-cf-notice"
FOLLOW_UP = f"printf '%s\\n' {TOKEN}"

PLACES = ("after-job-end", "before-follow-up-begin", "inside-job-frame", "inside-follow-up-frame")
READS = ("one-read", "split-reads")


class NoticeInValue(Exception):  # noqa: N818 - named for what was found
    """A job-control notice was read as a command's value; raised only by :func:`judge_notices`."""


def judge_notices(values: "dict[str, str]") -> None:
    """Raise :class:`NoticeInValue` naming every value, by its name, that holds a notice."""
    held = {name: value for name, value in values.items() if NOTICE.search(value)}
    if held:
        raise NoticeInValue(f"a job-control notice in the value of {sorted(held)}: {held}")


def _without_notices(value: str) -> str:
    """*value* with every notice line taken out: what the command itself printed."""
    return "\n".join(line for line in value.split("\n") if not NOTICE.match(line))


def _scripts() -> "list[Script]":
    return [
        Script("ran", JOB, lambda shell, holes: ("", 0)),
        Script("ran", FOLLOW_UP, lambda shell, holes: (f"{TOKEN}\n", 0)),
    ]


@dataclasses.dataclass
class Delivery:
    """What the double's shell delivered: every read's bytes as printed (before the terminal
    adds its carriage returns), and where each record sits.

    *marks* are offsets into the delivered stream, taken at the double's own
    hooks: ``<call>-framed`` before the call's BEGIN record, ``<call>-end``
    before its output and END record, ``<call>-closed`` after them, and
    ``notice-start`` and ``notice-end`` around the notice.
    """

    notice: bytes
    chunks: "list[bytes]" = dataclasses.field(default_factory=list)
    marks: "dict[str, int]" = dataclasses.field(default_factory=dict)


#: Where each placement puts the notice: the mark it must end or start at, and the mark it
#: must come after, as ``(notice edge, mark, after)``.
PLACED = {
    "after-job-end": ("notice-start", "job-closed", None),
    "before-follow-up-begin": ("notice-end", "follow-up-framed", "job-closed"),
    "inside-job-frame": ("notice-end", "job-end", "job-framed"),
    "inside-follow-up-frame": ("notice-end", "follow-up-end", "follow-up-framed"),
}


def assert_delivered(seen: Delivery, place: str, reads: str) -> None:
    """The notice was delivered once, at *place*, in one read or cut at its two edges."""
    stream = b"".join(seen.chunks)
    start, end = seen.marks.get("notice-start"), seen.marks.get("notice-end")
    assert start is not None, f"no notice was printed: {seen.marks}"
    assert end is not None, f"no notice was printed: {seen.marks}"
    assert stream[start:end] == seen.notice, f"{stream[start:end]!r} is not the notice"
    assert stream.count(seen.notice) == 1, f"the notice was delivered other than once: {stream!r}"
    edge, mark, after = PLACED[place]
    assert seen.marks[edge] == seen.marks.get(mark), f"the notice is not at {mark}: {seen.marks}"
    if after is not None:
        assert seen.marks[after] < start, f"the notice is not after {after}: {seen.marks}"
    ends = list(itertools.accumulate(len(chunk) for chunk in seen.chunks))
    if reads == "split-reads":
        assert {start, end} <= {0, *ends}, f"the reads were not cut at the notice: {seen.chunks}"
        return
    holding = next(chunk for chunk, at in zip(seen.chunks, ends, strict=True) if start < at)
    whole = f"the notice did not arrive in one read with a frame record: {seen.chunks}"
    assert seen.notice in holding, whole
    assert b"__OTTO_" in holding, whole


def _noticing(monkeypatch: pytest.MonkeyPatch, words: str, place: str, reads: str) -> Delivery:
    """Have the double's shell print *words*' notice at *place*, in one read or split from it.

    Returns the delivery, filled as the calls run.
    """
    seen = Delivery(NOTICES[words].encode())
    run_framed = _shell.Shell._run_framed
    close_frame = _shell.Shell._close_frame
    read_available = _shell.Shell.read_available

    def offset(self) -> int:
        return sum(len(chunk) for chunk in seen.chunks) + len(self._out)

    def mark(self, name: str) -> None:
        seen.marks[name] = offset(self)

    def printed_notice(self) -> None:
        mark(self, "notice-start")
        self.print(NOTICES[words])
        mark(self, "notice-end")

    def call_of(frame) -> "str | None":
        return {JOB: "job", FOLLOW_UP: "follow-up"}.get(_shell.unquoted_body(frame.cmd))

    def framed(self, frame) -> None:
        call = call_of(frame)
        if call == "follow-up" and place == "before-follow-up-begin":
            printed_notice(self)
        if call is not None:
            mark(self, f"{call}-framed")
        run_framed(self, frame)

    def closed(self) -> None:
        call = None if self._frame is None else call_of(self._frame)
        if f"inside-{call}-frame" == place:
            printed_notice(self)
        if call is not None:
            mark(self, f"{call}-end")
        close_frame(self)
        if call is not None:
            mark(self, f"{call}-closed")
        if call == "job" and place == "after-job-end":
            printed_notice(self)

    def read_cut(self) -> bytes:
        at = sum(len(chunk) for chunk in seen.chunks)
        edges = [seen.marks.get("notice-start"), seen.marks.get("notice-end")]
        cuts = [
            edge - at
            for edge in edges
            if reads == "split-reads" and edge is not None and 0 < edge - at < len(self._out)
        ]
        rest = bytes(self._out[cuts[0] :]) if cuts else b""
        if cuts:
            self._out[cuts[0] :] = b""
        seen.chunks.append(bytes(self._out))
        out = read_available(self)
        self._out += rest
        return out

    monkeypatch.setattr(_shell.Shell, "_run_framed", framed)
    monkeypatch.setattr(_shell.Shell, "_close_frame", closed)
    monkeypatch.setattr(_shell.Shell, "read_available", read_cut)
    return seen


async def _two_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> "tuple[CommandResult, CommandResult, Ledger]":
    load_scripts()
    monkeypatch.setattr(_shell, "SCRIPTS", [*_scripts(), *_shell.SCRIPTS])
    world = build_world("base")
    ledger = Ledger()
    recorder = Recorder(ledger)
    with installed(world, recorder, ledger, where="job notices"):
        host = build_host(world, "base", None)
        try:
            first = (await host.run(JOB)).only  # value judged by judge_notices
            follow = (await host.run(FOLLOW_UP)).only  # value judged by judge_notices
        finally:
            await host.close()
    return first, follow, ledger


_CARRIED = pytest.mark.xfail(
    strict=True,
    raises=NoticeInValue,
    reason="a job-control notice is read as a command's output (#1668)",
)


def _variants() -> "list[object]":
    return [
        pytest.param(
            place,
            reads,
            id=f"{place}-{reads}",
            marks=[_CARRIED] if place.startswith("inside-") else [],
        )
        for place in PLACES
        for reads in READS
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("words", sorted(NOTICES))
@pytest.mark.parametrize(("place", "reads"), _variants())
async def test_no_job_notice_reaches_a_value(monkeypatch, words, place, reads):
    """Both calls complete with their own value and code; then neither value holds the notice."""
    seen = _noticing(monkeypatch, words, place, reads)
    first, follow, ledger = await _two_calls(monkeypatch)
    label = f"{words} notice {place} ({reads})"
    assert not ledger.faults, f"{label}: {ledger.faults}"
    assert_delivered(seen, place, reads)
    assert first.retcode == 0, f"{label}: `{JOB}` exited {first.retcode}"
    assert _without_notices(first.output) == "", f"{label}: `{JOB}` gave {first.output!r}"
    assert follow.retcode == 0, f"{label}: the follow-up exited {follow.retcode}"
    assert _without_notices(follow.output) == TOKEN, (
        f"{label}: the follow-up answered {follow.output!r}"
    )
    judge_notices({"job": first.output, "follow-up": follow.output})


@pytest.mark.parametrize("words", sorted(NOTICES))
def test_control_a_notice_in_a_value_is_refused_and_a_clean_value_taken(words):
    """The notice judge refuses a planted notice, alone or after an answer, and takes none."""
    with pytest.raises(NoticeInValue):
        judge_notices({"planted": NOTICES[words]})
    with pytest.raises(NoticeInValue):
        judge_notices({"planted": f"{TOKEN}\n{NOTICES[words]}"})
    judge_notices({"clean": TOKEN, "empty": ""})


def _inside_job(notice: bytes) -> Delivery:
    """A delivery the inside-job placement takes: BEGIN, the notice, END, in one read."""
    chunk = b"__OTTO_x_BEGIN__\n" + notice + b"__OTTO_x_END__0__\n"
    start = chunk.index(notice)
    end = start + len(notice)
    marks = {"job-framed": 0, "notice-start": start, "notice-end": end, "job-end": end}
    return Delivery(notice, [chunk], {**marks, "job-closed": len(chunk)})


def _refused(seen: Delivery, place: str, reads: str) -> bool:
    try:
        assert_delivered(seen, place, reads)
    except AssertionError:
        return True
    return False


@pytest.mark.parametrize("words", sorted(NOTICES))
def test_control_the_delivery_check_refuses_a_notice_missing_misplaced_or_uncut(words):
    """Delivery, placement and the cut are each proved, not assumed."""
    notice = NOTICES[words].encode()
    assert not _refused(_inside_job(notice), "inside-job-frame", "one-read")
    missing = _inside_job(notice)
    missing.chunks = [b"__OTTO_x_BEGIN__\n__OTTO_x_END__0__\n"]
    assert _refused(missing, "inside-job-frame", "one-read")
    in_the_follow_up = _inside_job(notice)
    in_the_follow_up.marks["follow-up-end"] = in_the_follow_up.marks.pop("job-end")
    assert _refused(in_the_follow_up, "inside-job-frame", "one-read")
    assert _refused(_inside_job(notice), "inside-job-frame", "split-reads")


def _cut(seen: Delivery, *at: int) -> Delivery:
    """*seen* with its one read cut at each offset of *at*."""
    stream = b"".join(seen.chunks)
    edges = [0, *at, len(stream)]
    seen.chunks = [stream[one:two] for one, two in itertools.pairwise(edges)]
    return seen


@pytest.mark.parametrize("words", sorted(NOTICES))
def test_control_each_clause_of_the_delivery_check_refuses_its_own_fault(words):
    """Every clause of :func:`assert_delivered` is the one that refuses some delivery."""
    notice = NOTICES[words].encode()
    base = _inside_job(notice)
    start, end = base.marks["notice-start"], base.marks["notice-end"]
    assert not _refused(_cut(_inside_job(notice), start, end), "inside-job-frame", "split-reads")
    alone = _cut(_inside_job(notice), start, end)
    assert _refused(alone, "inside-job-frame", "one-read")
    halved = _cut(_inside_job(notice), start + 2)
    assert _refused(halved, "inside-job-frame", "one-read")
    unrelated = _inside_job(notice)
    unrelated.chunks = [
        unrelated.chunks[0][:start] + b"x" * len(notice) + unrelated.chunks[0][end:]
    ]
    assert _refused(unrelated, "inside-job-frame", "one-read")
    twice = _inside_job(notice)
    twice.chunks = [twice.chunks[0] + notice]
    assert _refused(twice, "inside-job-frame", "one-read")
    shifted = _inside_job(notice)
    for name in ("notice-start", "notice-end", "job-end"):
        shifted.marks[name] += 1
    assert _refused(shifted, "inside-job-frame", "one-read")
    early = _inside_job(notice)
    early.marks["job-framed"] = start + 1
    assert _refused(early, "inside-job-frame", "one-read")
