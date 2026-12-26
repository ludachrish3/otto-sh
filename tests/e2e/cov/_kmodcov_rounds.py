"""The stability lane's rounds: what the guest's script reports, and what each round must count.

``kmodcov_rounds.sh`` runs inside the guest, since hundreds of rounds driven command by
command from here would measure the connection. It reports a line a round, which
:func:`judge_progress` reads while the script runs, and keeps the counter files that
:func:`count_faults` decodes afterwards.
"""

import re
from dataclasses import dataclass, field
from pathlib import Path

from tests.e2e.cov._kmodcov_cells import CellBuild, line_counts
from tests.e2e.cov._kmodcov_session import (
    DEMO,
    DEMO2,
    DRAINED,
    ENQUEUE_CALLS,
    ENQUEUED,
    EXIT_LINE,
    INIT_LINE,
    MIX,
    TICKS,
    UNITS,
)
from tests.e2e.cov._project5_build import DEMO2_SRC, DEMO_SRC, _line_of

SCRIPTS = tuple(Path(__file__).with_name(n) for n in ("kmodcov_lib.sh", "kmodcov_rounds.sh"))
CHECKPOINTS = ("dump", "reset-dump", "unload")
"""Where a round's counter files are taken: after the first exercise, after a reset and a
second exercise, and after the unload."""

TICK = 5
COMMANDS = [*((DEMO, c) for c in MIX), (DEMO2, f"tick {TICK}")]
"""One exercise: the demo's mix, then the second consumer's ticks."""

COUNTED_UNITS = [(module, unit) for module, units in UNITS.items() for unit in units]
"""The counter files of a checkpoint, in the order the script numbers them from 1."""

DROPPED = ("demo_policy.c", _line_of(DEMO_SRC / "demo_policy.c", "return -ENOSPC;"))
DEMO2_INIT = ("demo2_main.c", _line_of(DEMO2_SRC / "demo2_main.c", 'pr_info("loaded'))
DEMO2_EXIT = ("demo2_main.c", _line_of(DEMO2_SRC / "demo2_main.c", 'pr_info("unloaded after'))

_EXERCISE = {ENQUEUE_CALLS: 6, ENQUEUED: 3, DROPPED: 3, DRAINED: 1, TICKS: TICK}
ROUND_EXPECTED = {
    "dump": {**_EXERCISE, INIT_LINE: 1, DEMO2_INIT: 1, EXIT_LINE: 0, DEMO2_EXIT: 0},
    # The reset cleared the init's counts with the first exercise's.
    "reset-dump": {**_EXERCISE, INIT_LINE: 0, DEMO2_INIT: 0, EXIT_LINE: 0, DEMO2_EXIT: 0},
    # A dump clears nothing, so the unload's file holds the second exercise too.
    "unload": {**_EXERCISE, INIT_LINE: 0, DEMO2_INIT: 0, EXIT_LINE: 1, DEMO2_EXIT: 1},
}
"""Per checkpoint, the exact hits of each named line of both consumers."""


@dataclass(frozen=True)
class Round:
    """One line of the script's report."""

    number: int
    digests: "tuple[str, str, str]"
    """One digest per checkpoint, over all of its counter files."""
    modules: int
    """How many of our modules the kernel still listed at the round's end."""
    rc: int


@dataclass(frozen=True)
class Progress:
    """What the script has reported so far."""

    rounds: "list[Round]" = field(default_factory=list)
    end: "str | None" = None
    """The script's last line, once it has written it."""
    stray: "list[str]" = field(default_factory=list)
    """Lines that are neither a round nor the end."""


_ROUND = re.compile(r"round (\d+) dump=(\S*) reset-dump=(\S*) unload=(\S*) modules=(\d+) rc=(\d+)$")


def parse_progress(text: str) -> Progress:
    """Read the script's report; a last line without its newline is still being written."""
    rounds: "list[Round]" = []
    stray: "list[str]" = []
    end = None
    for line in text.splitlines(keepends=True):
        if not line.endswith("\n"):
            break
        said = line.strip()
        found = _ROUND.fullmatch(said)
        if found is not None and end is None:
            n, d1, d2, d3, modules, rc = found.groups()
            rounds.append(Round(int(n), (d1, d2, d3), int(modules), int(rc)))
        elif re.match(r"(done|stopped) ", said) and end is None:
            end = said
        elif said:
            stray.append(said)
    return Progress(rounds, end, stray)


def judge_progress(text: str, elapsed_s: float, budget_s: float, rounds: int) -> "str | None":
    """Return why the run has failed, or None while it is well: running, or done as asked.

    *elapsed_s* is the time since the report last grew, and *budget_s* what one round may
    take: a script that died, or a guest that hung, says nothing more, and this is what
    sees it.
    """
    progress = parse_progress(text)
    for place, r in enumerate(progress.rounds, start=1):
        if r.rc != 0:
            return f"round {r.number} failed: {progress.end or 'the script has not said where'}"
        if r.modules != 0:
            return f"round {r.number} ended with {r.modules} of our modules still loaded"
        if r.number != place:
            return f"round {place} is missing: the report goes on with round {r.number}"
    if progress.stray:
        return f"the script reported {progress.stray[0]!r}"
    if progress.end is None:
        if elapsed_s > budget_s:
            return (
                f"nothing new for {elapsed_s:.0f} s after round {len(progress.rounds)} "
                f"(one round may take {budget_s:.0f} s)"
            )
        return None
    if progress.end != f"done {rounds}" or len(progress.rounds) != rounds:
        return f"{progress.end!r} after {len(progress.rounds)} rounds, where {rounds} were asked"
    return None


def rounds_that_differ(progress: Progress) -> "list[int]":
    """Return the rounds whose counter files are not the first round's, byte for byte."""
    return [r.number for r in progress.rounds if r.digests != progress.rounds[0].digests]


def count_faults(
    build: CellBuild, kept: Path, rounds: "list[int]", gcov: "list[str]", work: Path
) -> "list[str]":
    """Return every named line whose count is not the expected one in the kept *rounds*.

    *kept* is the script's ``kept`` directory, fetched off the guest.
    """
    faults = []
    for n in rounds:
        for checkpoint in CHECKPOINTS:
            taken = kept / str(n) / checkpoint
            counts: "dict[str, dict[int, int]]" = {}
            for module, src in ((DEMO, DEMO_SRC), (DEMO2, DEMO2_SRC)):
                data = {
                    unit: (taken / str(place)).read_bytes()
                    for place, (owner, unit) in enumerate(COUNTED_UNITS, start=1)
                    if owner == module
                }
                found = line_counts(
                    build.objects[module], data, work / str(n) / checkpoint / module, gcov, src
                )
                counts.update({f"{unit}.c": lines for unit, lines in found.items()})
            for (name, line), want in ROUND_EXPECTED[checkpoint].items():
                got = counts[name].get(line)
                if got != want:
                    faults.append(f"round {n} {checkpoint}: {name}:{line} counts {got}, not {want}")
    return faults
