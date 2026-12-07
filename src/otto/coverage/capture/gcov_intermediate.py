"""Reading gcov's intermediate text output (``-i``) into tracefile records.

GCC 4.9 to 8 and ``llvm-cov gcov`` write one ``.gcov`` file per data file in
a line-oriented form: ``file:`` starts a source, then ``function:``,
``lcount:`` and ``branch:`` lines describe it. :func:`parse_intermediate`
turns that text into the records lcov 2.0 would have written for it.
"""

import re

from ..merge.tracefile import SourceRecord
from .gcov_run import GcovOutputError, absolute_source, resolve_sources

# ``function:<line>[,<end>],<count>,<name>``; the end line is present only when
# two comma-terminated numbers follow the colon.
_FUNCTION = re.compile(r"function:(\d+)(?:,(\d+))?,(\d+),(.+)")
# ``lcount:<line>,<count>[,<flag>]``; the flag is not used.
_LCOUNT = re.compile(r"lcount:(\d+),(\d+)(?:,.*)?")
_BRANCH = re.compile(r"branch:(\d+),(taken|nottaken|notexec)")
_BRANCH_TAKEN = {"taken": 1, "nottaken": 0, "notexec": None}


def intermediate_source_names(texts: list[str]) -> list[str]:
    """Return the source names the ``file:`` lines of *texts* give, as gcov wrote them."""
    return [
        line[len("file:") :]
        for text in texts
        for line in text.splitlines()
        if line.startswith("file:")
    ]


def parse_intermediate(text: str, data_dir: str) -> dict[str, SourceRecord]:
    """Return the records of one intermediate-text report, keyed by source path.

    :func:`parse_intermediate_reports` of the one report.
    """
    return parse_intermediate_reports([text], data_dir)


def parse_intermediate_reports(texts: list[str], data_dir: str) -> dict[str, SourceRecord]:
    """Return the records of the intermediate-text reports of one gcov run, keyed by source path.

    A relative ``file:`` name resolves against *data_dir*; lines before a
    report's first ``file:`` are ignored, as is any line of another kind,
    and a ``file:`` with no line of its own adds no record. A source named
    twice under one name adds both; two spellings of one file keep the later
    spelling's (:func:`~otto.coverage.capture.gcov_run.resolve_sources`).
    Branches are all block 0 and numbered in order from the latest
    ``lcount:`` line, so a line repeated for another instance numbers its
    branches from 0 again; ``taken`` is 1, ``nottaken`` 0 and ``notexec``
    never reached. A ``function:``, ``lcount:`` or ``branch:`` line of the
    wrong shape (a negative count among them) raises
    :class:`GcovOutputError`. Text with no ``file:`` line returns no records.
    """
    by_name: dict[str, SourceRecord] = {}
    for text in texts:
        _read_report(text, data_dir, by_name)
    return resolve_sources(by_name, data_dir)


def _read_report(text: str, data_dir: str, by_name: dict[str, SourceRecord]) -> None:
    """Add one report's counts to *by_name*, keyed by the source name as written."""
    name: str | None = None
    branch_number = 0
    for line in text.splitlines():
        if line.startswith("file:"):
            name = line[len("file:") :]
            continue
        if name is None or not line.startswith(("lcount:", "function:", "branch:")):
            continue
        record = by_name.get(name)
        if record is None:
            record = by_name[name] = SourceRecord(absolute_source(name, data_dir))
        if line.startswith("lcount:"):
            match = _matched(_LCOUNT, line)
            record.add_line(int(match[1]), int(match[2]))
            branch_number = 0
        elif line.startswith("function:"):
            match = _matched(_FUNCTION, line)
            fn_name = match[4]
            record.add_function(fn_name, int(match[1]), int(match[2]) if match[2] else None)
            record.add_function_hits(fn_name, int(match[3]))
        elif line.startswith("branch:"):
            match = _matched(_BRANCH, line)
            record.add_branch(int(match[1]), 0, branch_number, _BRANCH_TAKEN[match[2]])
            branch_number += 1


def _matched(pattern: re.Pattern[str], line: str) -> re.Match[str]:
    """Return *pattern*'s full match of *line*; a line of the wrong shape is an output error."""
    match = pattern.fullmatch(line)
    if match is None:
        raise GcovOutputError(f"malformed intermediate line: {line!r}")
    return match
