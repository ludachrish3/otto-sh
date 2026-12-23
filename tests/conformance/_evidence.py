"""What a run says it will leave, and the check that it did.

A part of the bed selection (``make conformance-bed-unix``, ``-guests``) is judged against
the committed matrix from its own records alone, so the judge must know what a COMPLETE set
of them is. The run says so before its first test: :func:`write_manifest` lists the record
each selected item will leave and each domain exclusion the run expects, and
:func:`evidence_errors` holds the directory to that list afterwards. A record deleted from a
green run, one planted in its place, a leftover of an earlier run and a run killed half way
each fail it, and none can be told from a clean run by reading the records alone, which is
why the list is written first.

The record format is ``_observation.py``'s; this module only says which records are owed.
The rules a part is judged by are stated once, in ``docs/contributing.md`` (the parts of
``conformance-bed``).
"""

import json
from collections.abc import Iterable
from pathlib import Path

from otto.utils import atomic_write_bytes
from tests.conformance._observation import record_filename
from tests.conformance._venue import cell_budget

MANIFEST = "expected.jsonl"
"""The file a run writes into its observations directory before its tests start: its header,
then a line for each record the run is expected to leave (:func:`planned_entry`). Not a
``.json`` file, so ``read_records`` never mistakes it for a record."""


class ManifestError(ValueError):
    """The manifest is there and is not what :func:`write_manifest` writes."""


_ENTRY_KEYS = ("file", "kind", "contract", "cell_label", "element")


def planned_entry(record: dict) -> dict:
    """One line of the manifest: the file *record* will be written to, and what it is about.

    *record* is ``planned_record``'s or ``exclusion_record``'s.
    """
    return {"file": record_filename(record), **{key: record[key] for key in _ENTRY_KEYS[1:]}}


def manifest_header(*, run: str, part: "str | None", venue: str) -> dict:
    """The first line of the manifest: whose list it is and the budget the run drew under."""
    budget = cell_budget()
    return {
        "run": run,
        "part": part,
        "venue": venue,
        "cells": "all" if budget is None else str(budget),
    }


def write_manifest(directory: Path, header: dict, entries: "Iterable[dict]") -> Path:
    """Write the manifest into *directory*, replacing one a worker of this run wrote.

    Every xdist worker collects the same items and writes the same list, so the write is
    :func:`otto.utils.atomic_write_bytes`: a reader never sees half of one.
    """
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / MANIFEST
    lines = [header, *sorted(entries, key=lambda entry: entry["file"])]
    atomic_write_bytes(path, "".join(json.dumps(line) + "\n" for line in lines).encode("utf-8"))
    return path


def read_manifest(directory: Path) -> "tuple[dict, list[dict]] | None":
    """The manifest in *directory* as ``(header, entries)``, or ``None`` when it has none.

    Raises :class:`ManifestError` naming the file when it is empty, unreadable, or holds a line
    that is not what :func:`write_manifest` writes: the caller turns that into a refusal.
    """
    path = directory / MANIFEST
    if not path.is_file():
        return None
    try:
        lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]
    except (OSError, ValueError) as exc:
        raise ManifestError(f"{path} is not readable ({exc!r})") from exc
    if not lines:
        raise ManifestError(f"{path} is empty")
    header, entries = lines[0], lines[1:]
    if not isinstance(header, dict):
        raise ManifestError(f"{path}: its first line is not the run's header")
    for number, entry in enumerate(entries, start=2):
        if not isinstance(entry, dict) or not all(
            isinstance(entry.get(key), str) for key in _ENTRY_KEYS
        ):
            raise ManifestError(f"{path}: line {number} is not a planned record")
    names = [entry["file"] for entry in entries]
    twice = sorted({name for name in names if names.count(name) > 1})
    if twice:
        raise ManifestError(
            f"{path}: {', '.join(twice)} is planned twice, and one file cannot be two records"
        )
    return header, entries


def _what(entry: dict) -> str:
    return (
        f"the {entry['kind']} of {entry['contract']} on {entry['cell_label']} "
        f"(element {entry['element']})"
    )


def _read_record(path: Path) -> dict:
    """The record in *path*; :class:`ValueError` when it is JSON of another shape."""
    record = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(record, dict):
        return record
    raise ManifestError(f"{path.name} holds a {type(record).__name__}, not a record")


def header_errors(header: dict, *, run: str, part: str) -> "list[str]":
    """Why the list is not the list of run *run* of *part*, drawn exhaustively on the bed.

    A part is judged only on an exhaustive run: a cell it did not draw would read as a cell
    it lost. The venue is the bed's, never another's.
    """
    return [
        f"run {run}: its list says {key} {header.get(key)!r}, not {want!r}"
        for key, want in (("run", run), ("part", part), ("venue", "bed"), ("cells", "all"))
        if header.get(key) != want
    ]


def record_errors(directory: Path, entries: "list[dict]", *, run: str) -> "list[str]":
    """Why the records in *directory* are not the ones *entries* lists, for run *run*.

    A record the list names and the directory lacks (the line names the cell, element,
    contract and run), a record it does not list, one that carries another run id or none,
    two files that hold one record, and a file whose name is not its record's or that is not
    a record at all.
    """
    problems: "list[str]" = []
    planned = {entry["file"]: entry for entry in entries}
    held: "dict[str, list[str]]" = {}
    for path in sorted(directory.glob("*.json")):
        try:
            record = _read_record(path)
            identity = record_filename(record)
        except (OSError, ValueError, KeyError) as exc:
            problems.append(f"run {run}: {path} is not a readable record ({exc!r})")
            continue
        held.setdefault(identity, []).append(path.name)
        about = (
            f"{record.get('kind')} of {record.get('contract')} on {record.get('cell_label')} "
            f"(element {record.get('element')})"
        )
        if record.get("run") != run:
            problems.append(
                f"run {run}: {path.name} ({about}) carries run id {record.get('run')!r}"
            )
        elif identity not in planned:
            problems.append(f"run {run}: {path.name} ({about}) is not a record this run planned")
    for identity, names in sorted(held.items()):
        if len(names) > 1 or names != [identity]:
            about = _what(planned[identity]) if identity in planned else identity
            problems.append(
                f"run {run}: {about} is held by {len(names)} file(s), {', '.join(names)}, "
                f"and a record is one file named {identity}"
            )
    problems += [
        f"run {run}: {_what(entry)} was planned and {entry['file']} was not written"
        for name, entry in sorted(planned.items())
        if name not in held
    ]
    return problems


def evidence_errors(directory: Path, *, run: str, part: str) -> "list[str]":
    """Why *directory* is not the complete record of run *run* of *part*; empty when it is.

    Judged before any record is folded: the list is read (:func:`read_manifest`), held to
    the run (:func:`header_errors`), and the records are held to the list
    (:func:`record_errors`). The directory is the run's own output, so the fix is always to
    run the part again, never to edit it.
    """
    try:
        read = read_manifest(directory)
    except ManifestError as exc:
        problems = [f"run {run}: {exc}"]
    else:
        if read is None:
            problems = [
                (
                    f"run {run}: {directory} holds no {MANIFEST}, so there is no list of the "
                    f"records this run owes"
                )
            ]
        else:
            header, entries = read
            problems = header_errors(header, run=run, part=part) or record_errors(
                directory, entries, run=run
            )
    if problems:
        problems.append(
            f"{len(problems)} problem(s) in {directory}: it is not the whole record of run "
            f"{run}, so nothing was judged; run `make conformance-bed-{part}` again"
        )
    return problems
