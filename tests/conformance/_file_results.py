"""What a transfer's result says of each file, matched the one way every contract matches it.

A leaf: ``tests/conformance/_options.py`` reads a refusal a transfer answers for its file with
these, and ``tests/conformance/_transferred.py`` and the transfer contracts everything else.
"""

import re
from collections.abc import Iterable, Mapping
from pathlib import Path, PurePath
from typing import Any

from otto.result import Result, Status

Got = Any
"""What a transfer gave back: its :class:`~otto.result.Result`, or the owed refusal it
raised."""

FAILURES = frozenset({Status.Failed, Status.Error})
"""The statuses a transfer that ran and answered failure carries: never ``NotRun`` (a dry
run declined it) nor ``Skipped`` (which ``Result.is_ok`` passes)."""


def failed(got: Got) -> bool:
    """Whether *got* is a transfer that ran and answered failure (a result, not an error
    raised): its status one of :data:`FAILURES`."""
    return isinstance(got, Result) and got.status in FAILURES


def entry_of(got: Got, key: "Path | PurePath") -> "Result | None":
    """*got*'s per-file entry for *key*, or ``None`` where it has none."""
    entry = got.value.get(key) if isinstance(got, Result) and isinstance(got.value, dict) else None
    return entry if isinstance(entry, Result) else None


def keyed_by(got: Got, sources: "Iterable[PurePath]") -> bool:
    """Whether *got*'s per-file entries are keyed by exactly *sources*, none missing and none
    beside them: THE ONE TEST that a caller can tell which file of a batch an entry is."""
    return (
        isinstance(got, Result) and isinstance(got.value, dict) and set(got.value) == set(sources)
    )


def entry_said(got: Got, key: "Path | PurePath") -> str:
    """What *got*'s per-file entry for *key* says; empty where it has none: THE ONE READING
    of a file's own message."""
    entry = entry_of(got, key)
    return entry.msg if entry is not None else ""


def shape_pattern(
    shape: str, path: PurePath, source: "PurePath | None" = None, **named: object
) -> str:
    """*shape* as a regex about *path* (its ``{path}``), *source* (its ``{source}``) and
    whatever else it names (*named*), each escaped: THE ONE FORMATTING of a measured message
    shape."""
    return shape.format(
        path=re.escape(str(path)),
        source=re.escape(str(source)) if source else "",
        **{key: re.escape(str(value)) for key, value in named.items()},
    )


def entry_matches(got: Got, key: "Path | PurePath", pattern: str) -> bool:
    """Whether *got*'s per-file entry for *key* matches *pattern*: THE ONE MATCHING of a
    file's own message against a shape."""
    return re.search(pattern, entry_said(got, key)) is not None


def entry_failed(got: Got, key: "Path | PurePath") -> bool:
    """Whether *got*'s per-file entry for *key* is a failure of its own (:func:`failed`)."""
    return failed(entry_of(got, key))


def failed_saying(got: Got, key: "Path | PurePath", pattern: str) -> bool:
    """Whether *got* answered failure, and so did its per-file entry for *key*, whose message
    matches *pattern*: THE ONE TEST of a file refused in a measured way."""
    return failed(got) and entry_failed(got, key) and entry_matches(got, key, pattern)


def joined_failures(got: Result) -> str:
    """What *got*, a transfer's result, owes of the whole call: the message of each file's
    failed entry, in the result's order, joined by ``"; "``, as a transfer folds them
    (``otto.host.transfer.base``)."""
    return "; ".join(entry_said(got, key) for key in got.value if entry_failed(got, key))


def only_failed_saying(got: Got, patterns: "Mapping[Any, str]") -> bool:
    """Whether *got* answered failure for each file of *patterns* and for no other, each saying
    its own pattern (:func:`failed_saying`), and says of the whole call what those entries say,
    in their order, and nothing else (:func:`joined_failures`). So a failure reported beside the
    files, a failed cleanup say, is another result, and so is one of the same words about
    another host."""
    return (
        bool(patterns)
        and keyed_by(got, patterns)
        and all(failed_saying(got, key, pattern) for key, pattern in patterns.items())
        and got.msg == joined_failures(got)
    )
