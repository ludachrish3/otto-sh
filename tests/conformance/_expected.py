"""The reviewed file of expected results, read and checked as text.

``tests/conformance/expected.toml`` holds every exception to "it works": a known failure, a
refusal of otto's own, a part nothing can ask, an answer that differs by route. Everything the
file does not name works. What an entry says of ONE route is ``_expected_at.py``; joined with the
parts an item has, ``_promise.py``.

Neither pytest nor otto is imported here, so a tool can read the file with Python alone.
"""

import functools
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import tomli

CONTRACT, CONTROL = "contract", "control"
"""The item an entry is about: a row's contract, or the control beside it."""

EXPECTS, REFUSES, NOT_COVERED, KNOWN_FAILURE = "expects", "refuses", "not_covered", "known_failure"
KINDS = (EXPECTS, REFUSES, NOT_COVERED, KNOWN_FAILURE)
"""The kinds of entry, in the order the file has them under one behaviour."""

LEG = "leg"
AXES = (
    "specimen",
    "profile",
    "host_class",
    "connection",
    "path",
    "command_frame",
    "landing",
    "entry",
    "login",
    "terminal",
    "transfer",
    "venue",
    LEG,
)
"""What ``where`` can name: each axis of a route (``otto.testing.route``), the venue and the leg."""

ITEM = "item"
"""The one part of an item that runs no named parts."""

UNCLASSIFIED = "unclassified"
"""The class of a refusal that is only a failed status."""

PATH = Path(__file__).with_name("expected.toml")


class ExpectedError(ValueError):
    """An entry that cannot be read, naming its behaviour, kind and issue or sentence."""


@dataclass(frozen=True)
class Leak:
    """Frame text a known defect leaves: in which places, and what it looks like."""

    places: "tuple[str, ...]"
    text: str
    """A regular expression (``tests/conformance/_sinks.py``, ``KnownLeak``)."""


@dataclass(frozen=True)
class Entry:
    """One exception to "it works"."""

    behaviour: str
    kind: str
    item: str
    says: str
    """What is so, in one sentence that begins in lower case and has no full stop."""

    where: "Mapping[str, tuple[str, ...]]"
    """The routes it is about: each axis named has one of its values. Empty for every route."""

    issue: "int | None" = None
    parts: "tuple[str, ...]" = ()
    """Patterns of the parts it is about; ``*`` is any text, ``/`` included."""

    hides: "tuple[str, ...]" = ()
    """Patterns of the parts that cannot be asked once the known failure has happened."""

    leaks: "Leak | None" = None
    refusal: "str | None" = None
    """The refusal's class by name, or :data:`UNCLASSIFIED`."""

    answer: "Mapping[str, object] | None" = None

    @property
    def sentence(self) -> str:
        """What a reader is told: :attr:`says`, and the issue where there is one."""
        return self.says if self.issue is None else f"{self.says} (#{self.issue})"


_FIELDS: "dict[str, tuple[frozenset[str], frozenset[str]]]" = {
    EXPECTS: (frozenset({"answer"}), frozenset()),
    REFUSES: (frozenset({"parts", "class"}), frozenset()),
    NOT_COVERED: (frozenset({"parts"}), frozenset()),
    KNOWN_FAILURE: (frozenset({"issue"}), frozenset({"fails", "hides", "leaks", "item"})),
}
"""Per kind, the fields it must have and those it may have, beside ``says`` and ``where``."""


def load(text: str) -> "tuple[Entry, ...]":
    """The entries of *text*, in its order.

    Raises:
        ExpectedError: an entry says something no reader of the file would understand.
    """
    return tuple(
        _entry(behaviour, kind, made)
        for behaviour, kinds in tomli.loads(text).items()
        for kind, listed in _table(behaviour, kinds).items()
        for made in _list(behaviour, kind, listed)
    )


@functools.cache
def entries() -> "Mapping[str, tuple[Entry, ...]]":
    """The committed file's entries, by behaviour."""
    return by_behaviour(load(PATH.read_text(encoding="utf-8")))


def by_behaviour(listed: "Iterable[Entry]") -> "Mapping[str, tuple[Entry, ...]]":
    """*listed* by behaviour, each group in the order given."""
    grouped: "dict[str, tuple[Entry, ...]]" = {}
    for entry in listed:
        grouped[entry.behaviour] = (*grouped.get(entry.behaviour, ()), entry)
    return grouped


def covers(patterns: "Sequence[str]", name: str) -> bool:
    """Whether one of *patterns* means *name*: a part that an item declares, never what a run
    reported, since a failure of another shape must not fit into a ``*``."""
    return any(_compiled(pattern).fullmatch(name) for pattern in patterns)


@functools.cache
def _compiled(pattern: str) -> "re.Pattern[str]":
    return re.compile(".*".join(map(re.escape, pattern.split("*"))))


def _table(behaviour: str, kinds: object) -> "dict[str, Any]":
    if not isinstance(kinds, dict) or not kinds:
        raise ExpectedError(f"{behaviour}: holds no entry")
    return kinds


def _list(behaviour: str, kind: str, listed: object) -> "list[dict[str, Any]]":
    if kind == "cannot":
        raise ExpectedError(f"{behaviour}: `cannot` is reserved until a check shows it")
    if kind not in KINDS:
        raise ExpectedError(f"{behaviour}: no kind {kind!r}; the kinds are {list(KINDS)}")
    if not isinstance(listed, list) or not listed or not all(isinstance(e, dict) for e in listed):
        raise ExpectedError(f"{behaviour}.{kind}: write each entry as [[{behaviour}.{kind}]]")
    return listed


def _entry(behaviour: str, kind: str, made: "dict[str, Any]") -> Entry:
    about = f"{behaviour}.{kind}, " + (
        f"#{made['issue']}" if "issue" in made else repr(made.get("says"))
    )
    needed, allowed = _FIELDS[kind]
    needed = needed | {"says", "where"}
    missing, unknown = sorted(needed - made.keys()), sorted(made.keys() - needed - allowed)
    if missing:
        raise ExpectedError(f"{about}: no {missing}; an entry for every route says `where = {{}}`")
    if unknown:
        raise ExpectedError(f"{about}: no such field: {unknown}")
    for field, value in made.items():
        right, what = _CHECKS[field]
        if not right(value):
            raise ExpectedError(f"{about}: `{field}` is {value!r}, not {what}")
    for axis, values in made["where"].items():
        if axis not in AXES:
            raise ExpectedError(f"{about}: no axis {axis!r}; the axes are {list(AXES)}")
        if not _is_texts(values):
            raise ExpectedError(f"{about}: `where.{axis}` is {values!r}, not a list of texts")
    item, leaks = made.get("item", CONTRACT), made.get("leaks")
    if kind == KNOWN_FAILURE:
        if "fails" not in made and leaks is None:
            raise ExpectedError(f"{about}: says neither what fails nor what leaks")
        if item == CONTROL and ("fails" in made or "hides" in made):
            raise ExpectedError(f"{about}: a control's body passes; only its frame text can leak")
        if "hides" in made and "fails" not in made:
            raise ExpectedError(f"{about}: hides parts and fails none")
    return Entry(
        behaviour=behaviour,
        kind=kind,
        item=item,
        says=made["says"],
        where={axis: tuple(values) for axis, values in made["where"].items()},
        issue=made.get("issue"),
        parts=tuple(made.get("fails") or made.get("parts") or ()),
        hides=tuple(made.get("hides", ())),
        leaks=None if leaks is None else Leak(tuple(leaks["places"]), leaks["text"]),
        refusal=made.get("class"),
        answer=made.get("answer"),
    )


def _is_text(value: object) -> bool:
    return isinstance(value, str) and bool(value)


def _is_texts(value: object) -> bool:
    return isinstance(value, list) and bool(value) and all(map(_is_text, value))


def _is_sentence(value: object) -> bool:
    return isinstance(value, str) and bool(value) and not value[0].isupper() and value[-1] != "."


def _is_leak(value: object) -> bool:
    if not isinstance(value, dict) or value.keys() != {"places", "text"}:
        return False
    try:
        re.compile(value["text"])
    except (re.error, TypeError):
        return False
    return _is_texts(value["places"]) and _is_text(value["text"])


_TEXTS = (_is_texts, "a list of texts with something in it")
_TABLE = (lambda value: isinstance(value, dict), "a table")
_CHECKS: "dict[str, tuple[Callable[[Any], bool], str]]" = {
    "says": (_is_sentence, "a sentence from lower case on with no full stop"),
    "where": _TABLE,
    "answer": _TABLE,
    "issue": (lambda value: type(value) is int and value > 0, "an issue number"),
    "parts": _TEXTS,
    "fails": _TEXTS,
    "hides": _TEXTS,
    "item": (lambda value: value in (CONTRACT, CONTROL), "an item"),
    "class": (_is_text, "the name of a class"),
    "leaks": (_is_leak, "places and a text that is a regular expression"),
}
"""Per field, whether a value is right, and what it should be."""
