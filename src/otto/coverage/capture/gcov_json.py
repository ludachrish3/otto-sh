"""Reading gcov's JSON output into tracefile records.

GCC 9 and later write one JSON document per data file (``--json-format``);
with ``--stdout`` several documents follow one another on one stream.
:func:`split_documents` separates them and :func:`parse_json` turns one into
the records lcov 2.0 would have written for it.
"""

import json
from typing import Any

from ..merge.tracefile import SourceRecord
from .gcov_run import GcovOutputError, absolute_source, resolve_sources


def split_documents(text: str) -> list[dict[str, Any]]:
    """Return every JSON document of *text*, in order.

    Documents may be separated by white space or follow one another directly.
    Anything that is not a sequence of JSON objects raises
    :class:`GcovOutputError`.
    """
    decoder = json.JSONDecoder()
    documents: list[dict[str, Any]] = []
    position = 0
    end = len(text)
    while True:
        while position < end and text[position].isspace():
            position += 1
        if position == end:
            return documents
        try:
            document, position = decoder.raw_decode(text, position)
        except json.JSONDecodeError as exc:
            raise GcovOutputError(f"unreadable JSON: {exc}") from exc
        if not isinstance(document, dict):
            raise GcovOutputError(f"a JSON document is a {type(document).__name__}, not an object")
        documents.append(document)


def _count(value: Any, where: str) -> int:
    """Return *value* as a count; a negative one is an output error naming *where*."""
    if value < 0:
        raise GcovOutputError(f"negative count {value} for {where}")
    return int(value)


def json_source_names(document: dict[str, Any]) -> list[str]:
    """Return the source names of one gcov JSON *document*, as gcov wrote them."""
    files = document.get("files")
    if not isinstance(files, list):
        raise GcovOutputError('no "files" list')
    return [entry["file"] for entry in files]


def parse_json(document: dict[str, Any], data_dir: str) -> dict[str, SourceRecord]:
    """Return the records of one gcov JSON *document*, keyed by source path.

    A relative source name resolves against the document's own
    ``current_working_directory``, else *data_dir*
    (:func:`~otto.coverage.capture.gcov_run.resolve_sources`). A source
    listed twice under one name keeps its later entry; two spellings of one
    file keep the later spelling's. Functions keep their mangled names.
    Every line entry adds its count, so a line listed under two functions
    sums. Branches are all block 0, numbered by position on their line; an
    exception branch uses its number but is not recorded, and a branch is
    never reached (``None``) when it has no count or its line has a zero
    count with an unexecuted block. A negative count raises
    :class:`GcovOutputError`.
    """
    json_source_names(document)
    base = document.get("current_working_directory") or data_dir
    by_name: dict[str, SourceRecord] = {}
    for entry in document["files"]:
        name = entry["file"]
        by_name[name] = _entry_record(entry, absolute_source(name, base))
    return resolve_sources(by_name, base)


def _entry_record(entry: dict[str, Any], path: str) -> SourceRecord:
    """Return the record of one ``files`` *entry* of a JSON document, for source *path*."""
    record = SourceRecord(path)
    for fn in entry.get("functions", []):
        name = fn["name"]
        record.add_function(name, fn["start_line"], fn.get("end_line"))
        record.add_function_hits(name, _count(fn["execution_count"], f"function {name} in {path}"))
    for line_entry in entry.get("lines", []):
        line = line_entry.get("line_number")
        count = line_entry.get("count")
        if line is None or count is None:
            continue
        count = _count(count, f"{path}:{line}")
        record.add_line(line, count)
        unreached = bool(line_entry.get("unexecuted_block")) and count == 0
        for number, branch in enumerate(line_entry.get("branches", [])):
            if branch.get("throw"):
                continue
            taken = branch.get("count")
            if taken is None or unreached:
                record.add_branch(line, 0, number, None)
            else:
                record.add_branch(
                    line, 0, number, _count(taken, f"branch {number} of {path}:{line}")
                )
    return record
