"""Which folders can hold tests of a marker, so a marker expression skips the others unread.

A lane names the tests it wants by a marker expression, and most lanes name no
folder, so that a new test tree is never forgotten. pytest then imports every
test module of the project, in every worker, before the expression picks:
minutes for a lane of a few hundred tests. :func:`may_select` tells from the
expression alone that nothing in a folder can be picked, and the root
conftest's ``pytest_ignore_collect`` skips that folder.

The table is the one place that says where these tests live, and every run
holds it to the truth: an item that carries a marker of :data:`MARKER_FOLDERS`
outside its folders is an error (:func:`misplaced`). Without that the test
would run in no lane, and nothing would say so. The hooks of both halves are in
:mod:`tests._fixtures.marker_folders_hooks`.
"""

import ast
import re
from collections.abc import Collection, Iterable
from pathlib import PurePosixPath

_BED = ("tests/integration", "tests/e2e")

GUARD_MARKER = "interpreter_agnostic"

WRITTEN_MARKERS = (GUARD_MARKER, "serial_timing")
"""The markers that stand in the test module itself, in words: no conftest stamps them.

So the module's text tells whether its tests carry one, without an import. A session that
wants the marker reads only the modules that name it, and one that leaves its tests
out skips the modules that are marked as a whole. Every run holds the text to the truth, as it
does the table: a test that its module's text speaks wrongly of is an error (:func:`misread`).
The session that skipped such a module cannot say so, but the other one reads it: a module that
does not name the marker is read by the session that leaves it out, and one marked as a whole by
the session that wants it. Every lane that leaves out ``serial_timing`` has a second run for it, and
every pull request runs the guards session and the unit sessions.
"""

MARKER_FOLDERS: "dict[str, tuple[str, ...]]" = {
    "integration": _BED,
    "embedded": _BED,
    "hops": _BED,
    "bed_guests": (*_BED, "tests/conformance"),
    "bed_modules": _BED,
    "conformance": ("tests/conformance",),
    "busybox": ("tests/busybox", "tests/unit/host"),
    "kmodcov": ("tests/e2e/cov",),
    GUARD_MARKER: ("tests/unit",),
}
"""Each marker whose lanes need only some folders, and those folders, from the checkout's root.

The conftests of some of these folders stamp the marker on all their tests. The two cannot
drift apart unseen: a stamp outside its row is refused, and a folder too many costs only time.
"""


_WHOLE_MODULE = {
    marker: re.compile(rf"^pytestmark = pytest\.mark\.{marker}$", re.MULTILINE)
    for marker in WRITTEN_MARKERS
}
"""For each, the one spelling that is read as "every test of this module carries it"."""


_PLAIN = re.compile(r"[\w\s()]+", re.ASCII)
"""The expressions pytest and Python read alike: names of word characters, the three operators,
parentheses. pytest's marker names may also hold ``[``, ``:``, ``-`` and more, which Python
reads as operators of its own, so an expression with one is not read here."""


def could_hold(path: PurePosixPath, marker: str) -> bool:
    """Whether *path*, a folder or a test module, lies in or holds a folder of *marker*."""
    homes = [PurePosixPath(home) for home in MARKER_FOLDERS[marker]]
    return any(path.is_relative_to(home) or home.is_relative_to(path) for home in homes)


def _value(node: ast.expr, known: "dict[str, bool]") -> "bool | None":
    """*node*'s value where *known* says which markers a test has; None when others decide."""
    if isinstance(node, ast.Name):
        return known.get(node.id)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        value = _value(node.operand, known)
        return None if value is None else not value
    if isinstance(node, ast.BoolOp):
        decides = isinstance(node.op, ast.Or)  # True decides an `or`, False an `and`
        values = [_value(operand, known) for operand in node.values]
        if decides in values:
            return decides
        return None if None in values else not decides
    return None  # a marker with arguments, or a word Python reads otherwise


def _written(source: str, marker: str) -> "bool | None":
    """Whether the tests of the module *source* carry *marker*, one of :data:`WRITTEN_MARKERS`.

    True: all of them. False: none. None: the text does not settle it.
    """
    if marker not in source:
        return False
    return True if _WHOLE_MODULE[marker].search(source) else None


def misread(source: str, markers: "Collection[str]") -> "list[str]":
    """The markers that the text of a module, *source*, says wrongly of a test with *markers*."""
    return [
        marker
        for marker in WRITTEN_MARKERS
        if _written(source, marker) not in (None, marker in markers)
    ]


def may_select(expression: str, path: PurePosixPath, source: "str | None" = None) -> bool:
    """Whether the marker *expression* may pick a test in *path*, from the checkout's root.

    *path* is a folder or a test module, and *source* the module's text; without it
    only the folder tells of :data:`WRITTEN_MARKERS`.

    True whenever the table does not settle it, so an expression this reader
    cannot follow costs time and never a test.
    """
    if not _PLAIN.fullmatch(expression):
        return True
    try:
        tree = ast.parse(expression.strip(), mode="eval")
    except SyntaxError:
        return True
    known = {marker: False for marker in MARKER_FOLDERS if not could_hold(path, marker)}
    for marker in WRITTEN_MARKERS if source is not None else ():
        written = _written(source, marker)
        if written is not None:
            known.setdefault(marker, written)  # outside its folder it is refused, not skipped
    return _value(tree.body, known) is not False


def misplaced(path: PurePosixPath, markers: "Iterable[str]") -> "list[str]":
    """The markers among *markers* whose folders do not hold the test module *path*."""
    return sorted(
        marker
        for marker in MARKER_FOLDERS.keys() & set(markers)
        if not any(path.is_relative_to(home) for home in MARKER_FOLDERS[marker])
    )
