"""Test selection: the name rule and the unknown-name message.

The pure selection logic behind ``otto test`` and :func:`otto.suite.run.run_tests`:
the one rule for whether a requested word selects a test (:func:`selects`):
a name (a test, a class, or a ``Class::test`` path, :func:`matches_name`) or
a node id (a test file, or a node in one, :class:`NodeId`); which words are
node ids (:func:`node_id_file`); and the did-you-mean message for a word
nothing matched (:func:`unknown_names_message`). The matching itself happens inside the run's
own pytest session (:class:`otto.suite.plugin.OttoPlugin`). It is a plain
library, independent of Typer.

This module never imports ``typer`` — the library raises library exceptions
(:class:`UnknownSelectionError` for a genuinely unknown test name); the CLI
adapter in ``otto.cli.test`` owns the translation to ``typer.BadParameter``.
"""

import difflib
from collections.abc import Mapping, Sequence
from pathlib import Path

from typing_extensions import Self, override

from ..errors import OttoError


def with_not_searched(message: str, not_searched: Sequence[str]) -> str:
    """Return *message* followed by one *not_searched* line per project, each on its own line."""
    return "\n".join([message, *not_searched]) if not_searched else message


class UnknownSelectionError(OttoError, ValueError):
    """A requested test name matched nothing despite a non-empty test universe.

    Raised by :func:`otto.suite.run.run_tests` when at least one requested
    name matched no test in any project's whole tree while there *were*
    collected tests to search — i.e. a genuine typo, not an empty selection —
    and when a node id names a file that is not there, a directory, or a
    file in no test directory of a project the run searches. The message
    carries the same did-you-mean suggestions the CLI has always shown,
    followed by one line per project the run did not search
    (``not_searched``); ``param_hint`` names the CLI parameter the selection
    came from so the CLI adapter can re-raise as ``typer.BadParameter`` with an identical
    rendering.

    Subclasses ``ValueError``, so callers that catch a generic ``ValueError``
    for "nothing matched" must catch this first to distinguish the typo case.
    """

    def __init__(
        self, message: str, *, param_hint: str = "NAMES", not_searched: Sequence[str] = ()
    ) -> None:
        super().__init__(with_not_searched(message, not_searched))
        self.param_hint = param_hint
        self.not_searched = list(not_searched)
        """One line per project the run did not search, already appended to the message."""


def base_test_name(name: str) -> str:
    """``test_param[a-b]`` → ``test_param`` (parametrization-insensitive match)."""
    return name.partition("[")[0]


def matches_name(wanted: str, classes: list[str], name: str) -> bool:
    """Whether the requested name *wanted* selects the test *name* nested in *classes*.

    *classes* is the test's enclosing classes, outermost first, and *name* its
    collected name (a parametrization suffix is ignored). *wanted* is split on
    ``::``; it matches when its parts are a contiguous run of
    ``classes + [base name]`` that either ends at the test (naming the test,
    optionally qualified by the classes right above it) or lies wholly inside
    *classes* (naming a class, whose every test it selects, at any depth).

    So for a ``test_x`` in ``TestOuter::TestInner``: ``test_x``,
    ``TestInner::test_x``, ``TestOuter::TestInner::test_x``, ``TestInner`` and
    ``TestOuter`` all match, while ``TestOuter::test_x`` does not -- it would
    name a ``test_x`` defined directly in ``TestOuter``.

    Nothing ranks one reading over the other: a name that is both a class's
    name and a test's name (possible under a custom ``python_functions``)
    selects both -- every test in the class and the test of that name.
    """
    parts = wanted.split("::")
    full = [*classes, base_test_name(name)]
    width = len(parts)
    for start in range(len(full) - width + 1):
        end = start + width
        if full[start:end] == parts and (end == len(full) or end <= len(classes)):
            return True
    return False


def node_id_file(word: str) -> str | None:
    """Return the file a selection *word* names, or ``None`` when *word* is a test or class name.

    A word names a file when the part before its first ``::`` ends in
    ``.py`` or holds a ``/``, and holds no ``[``. A name never does: a test
    or class name is a Python identifier, and a ``Class::test`` path is
    identifiers joined by ``::``. So no word that was a name before node ids
    were accepted reads as one now.
    """
    head = word.partition("::")[0]
    if "[" in head or not (head.endswith(".py") or "/" in head):
        return None
    return head


class NodeId(str):
    """A selection word naming a test file, or a node in one, as a pytest node id does.

    ``tests/test_a.py`` selects every test the file collects,
    ``tests/test_a.py::TestA`` every test in that class (at any depth),
    ``tests/test_a.py::TestA::test_x`` that test (every parametrization of
    it), and ``tests/test_a.py::test_x[2]`` one parametrization: pytest's own
    rule, where each part after the file names the next node down, by its
    name or by its name before ``[``.

    It is the word as written (it compares, hashes and prints as that
    string, so every list and message of names takes it as one) carrying
    :attr:`file`, the absolute path of the file in the form a session reaches
    it, which the caller resolved from the word.
    """

    __slots__ = ("file", "parts")

    file: str
    """Absolute path of the named file, in the form a session reaches it."""
    parts: tuple[str, ...]
    """The node names after the file, outermost first; empty for the whole file."""

    def __new__(cls, word: str, file: Path) -> Self:
        """Make the node id *word*, whose file part the caller resolved to *file*.

        Raises:
            UnknownSelectionError: a part after ``::`` is empty
                (``tests/test_a.py::``, ``tests/test_a.py::::test_x``).
        """
        self = super().__new__(cls, word)
        _, sep, rest = word.partition("::")
        # A parametrization id may itself hold "::": it belongs to the last part.
        nodes, bracket, param = rest.partition("[")
        parts = nodes.split("::") if sep else []
        if bracket:
            parts[-1] += bracket + param
        if "" in parts:
            # pytest refuses it too; reading it as the file would run every
            # test in it for a word cut short at its "::".
            raise UnknownSelectionError(f"{word!r} has an empty node after '::'")
        self.file = str(file)
        self.parts = tuple(parts)
        return self

    @override
    def __reduce__(self) -> tuple[type[Self], tuple[str, Path]]:
        """Rebuild it from its word and file (``copy``, ``pickle``, ``dataclasses.asdict``)."""
        return (type(self), (str(self), Path(self.file)))

    def selects(self, file: str, classes: list[str], name: str) -> bool:
        """Whether this node id selects the test *name*, in *classes*, of the file *file*."""
        if file != self.file:
            return False
        full = [*classes, name]
        if len(self.parts) > len(full):
            return False
        return all(
            p in (node, base_test_name(node)) for p, node in zip(self.parts, full, strict=False)
        )

    def spelled(self, classes: list[str], name: str) -> str:
        """Spell the node id of the test *name* in *classes* of this file, the file as written."""
        return "::".join([node_id_file(self) or "", *classes, name])


def selects(wanted: str, file: str, classes: list[str], name: str) -> bool:
    """Say whether the requested word *wanted* selects a test: THE selection rule.

    The test is *name* nested in *classes* in the file *file* (an absolute
    path in the form the session reaches it). A :class:`NodeId` selects by
    its file and nodes; any other word is a name (:func:`matches_name`).
    """
    if isinstance(wanted, NodeId):
        return wanted.selects(file, classes, name)
    return matches_name(wanted, classes, name)


def unknown_names_message(
    unknown: list[str],
    known: "set[str]",
    *,
    broken: list[str] | None = None,
    why: "Mapping[str, str] | None" = None,
) -> str:
    """Say which of *unknown* matched no collected test, each with its did-you-mean.

    *known* is every name the collected tests answer to
    (:func:`otto.config.project.selectable_names`). *broken* says, one line per
    file, which files did not collect (a name in one of them is unknown
    until it does). *why* gives, for a word in it, the reason it can match
    nothing, said in place of its did-you-mean. One sentence for a run and
    for ``--list-tests`` alike.
    """
    hints = []
    for n in unknown:
        close = difflib.get_close_matches(n, sorted(known), n=3)
        hint = f" (did you mean: {', '.join(close)}?)" if close else ""
        if why and n in why:
            hint = f" ({why[n]})"
        hints.append(f"{n!r}{hint}")
    return "; ".join([f"no collected test matches: {'; '.join(hints)}", *(broken or [])])
