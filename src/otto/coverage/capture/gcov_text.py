"""Reading gcov's classic text reports into tracefile records.

A gcov offering neither JSON nor intermediate text (GCC before 4.9) writes
one annotated ``.gcov`` report per source, run with ``-b -c -a``. The
reports carry line counts, branch counts grouped by basic block, and
function call counts; function start lines come from the notes file
(:func:`otto.coverage.merge.gcovfile.gcno_functions`).
:func:`parse_text` turns them into the records lcov 2.0 would have written.
"""

import re
from collections.abc import Iterator
from dataclasses import dataclass

from ..merge.gcovfile import GcnoFunction
from ..merge.tracefile import SourceRecord, record_for
from .gcov_run import GcovOutputError, absolute_source

_SOURCE_HEADER = re.compile(r"\s*-:\s*0:Source:(.*)")
_BLOCK = re.compile(r"\s*(\d+|\$+|%+):\s*(\d+)-block\s+(\d+)\s*")
_BRANCH_TAKEN = re.compile(r"branch\s+\d+\s+taken\s+(-?\d+)(?:\s+\(([^)]*)\))?.*")
_BRANCH_NEVER = re.compile(r"branch\s+\d+\s+never\s+executed.*")
_FUNCTION_CALLED = re.compile(r"function\s+(.+)\s+called\s+(-?\d+)\s+.*")
_SOURCE_LINE = re.compile(r"\s*([^:]+):\s*(\d+):.*")
_UNNAMED_BLOCK = -1  # sorts before every gcov block id


def _function_name(name: str) -> str:
    """Return *name* with the characters a tracefile uses as delimiters replaced by ``_``."""
    return name.replace(",", "_").replace("=", "_")


def _count(text: str, line: str) -> int:
    """Return *text* as a count; a negative or unreadable one is an output error."""
    try:
        value = int(text)
    except ValueError:
        raise GcovOutputError(f"unreadable count in {line!r}") from None
    if value < 0:
        raise GcovOutputError(f"negative count {value} in {line!r}")
    return value


@dataclass(frozen=True)
class _Report:
    """One report's counts as read, its branches still under gcov's own block ids."""

    counts: SourceRecord
    """Lines, function calls, and branches keyed ``(line, gcov block id, number)``."""
    has_lines: bool
    """Whether the report holds any source line at all."""


def _read_report(text: str) -> _Report:
    """Read one report's source lines, branches and function calls."""
    counts = SourceRecord("")
    highest = 0
    current_line = 0
    current_block = _UNNAMED_BLOCK
    branch_number = 0
    for line in text.splitlines():
        if match := _BLOCK.fullmatch(line):
            current_line, current_block, branch_number = int(match[2]), int(match[3]), 0
        elif match := _BRANCH_TAKEN.fullmatch(line):
            if match[2] != "throw":
                taken = _count(match[1], line)
                counts.add_branch(current_line, current_block, branch_number, taken)
            branch_number += 1
        elif _BRANCH_NEVER.fullmatch(line):
            counts.add_branch(current_line, current_block, branch_number, None)
            branch_number += 1
        elif match := _FUNCTION_CALLED.fullmatch(line):
            counts.add_function_hits(_function_name(match[1]), _count(match[2], line))
        elif line.startswith("call"):
            continue
        elif match := _SOURCE_LINE.fullmatch(line):
            number = int(match[2])
            if number <= highest:
                continue  # header data (line 0) or a line repeated for another instance
            highest = number
            current_line, current_block, branch_number = number, _UNNAMED_BLOCK, 0
            count = match[1].strip()
            if count == "-":
                continue
            if count[0] in "#=":
                counts.add_line(number, 0)
            else:
                counts.add_line(number, _count(count.removesuffix("*"), line))
    return _Report(counts=counts, has_lines=highest > 0)


@dataclass(frozen=True)
class _Branch:
    """One branch with its line's dense block number."""

    line: int
    block: int
    number: int
    taken: int | None


def _dense_branches(branches: dict[tuple[int, int, int], int | None]) -> Iterator[_Branch]:
    """Yield *branches* with each line's gcov block ids renumbered densely, ascending, from 0."""
    blocks: dict[int, list[int]] = {}
    for line, block, _number in branches:
        if block not in blocks.setdefault(line, []):
            blocks[line].append(block)
    dense = {
        (line, block): index
        for line, ids in blocks.items()
        for index, block in enumerate(sorted(ids))
    }
    for (line, block, number), taken in branches.items():
        yield _Branch(line, dense[(line, block)], number, taken)


def _source_name(text: str) -> str:
    """Return the source name of a report's ``Source:`` header."""
    for line in text.splitlines():
        if match := _SOURCE_HEADER.fullmatch(line):
            return match[1]
    raise GcovOutputError("no Source header")


def parse_text(
    reports: list[str], functions: list[GcnoFunction], data_dir: str
) -> dict[str, SourceRecord]:
    """Return the records of one data file's classic reports, keyed by absolute source path.

    Each report's ``Source:`` header names its source; a relative name, and
    a relative notes source, resolve against *data_dir*. A report without
    the header raises :class:`GcovOutputError`, as does a negative count.
    A report with no source line adds nothing.

    A line number not above the highest one already read is a repeat for
    another instance and is skipped. Branches belong to the block line
    before them, or to their source line when no block line intervenes,
    and are numbered from 0 after each; an exception (``throw``) branch uses
    its number but is not recorded. Each line's blocks are then numbered
    densely from 0: branches under the source line itself first, then gcov's
    block ids in ascending order.

    Functions come from *functions*, the notes' records for this data file:
    each whose source is this report's is recorded at its start line, with
    ``,`` and ``=`` in its name replaced by ``_``, and with zero calls plus
    those of its ``function … called`` lines.
    """
    records: dict[str, SourceRecord] = {}
    for text in reports:
        path = absolute_source(_source_name(text), data_dir)
        report = _read_report(text)
        if not report.has_lines:
            continue
        counts = report.counts
        record = record_for(records, path)
        named: set[str] = set()
        for fn in functions:
            name = _function_name(fn.name)
            if name in named or absolute_source(fn.source, data_dir) != path:
                continue
            named.add(name)
            record.add_function(name, fn.start_line)
            record.add_function_hits(name, counts.function_hits.get(name, 0))
        for number, count in counts.lines.items():
            record.add_line(number, count)
        for branch in _dense_branches(counts.branches):
            record.add_branch(branch.line, branch.block, branch.number, branch.taken)
    return records
