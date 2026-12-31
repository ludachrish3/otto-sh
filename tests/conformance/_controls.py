"""The POSITIVE CONTROLS: per surface, the test that proves its observable can go red.

Spec 2026-08-22 §5 refuses a ``measured-ok`` cell that does not name one. Its
reason is the whole of this module's job: run an assertion across profiles
without asking whether its observable can even MOVE on those profiles, and
"the matrix publishes ``measured-ok`` for cells that proved nothing -- the
guards-that-cannot-fail defect promoted to a *published* artifact, which is
worse than the silent version because the matrix is what people read instead
of the tests."

This is not a hypothetical failure in this tree. Three consecutive tasks of
this workstream each caught a guard that stayed green under mutation -- a
noxfile scanner blind to one spelling, a guard that de-duplicated a frozen
dataclass, an emitter reading the wrong phase. Every one of them looked
meaningful.

**A CONTROL ASSERTS THE INSTRUMENT, NOT THE PRODUCT**, and that is the line
that decides what belongs here. A contract says *the host answers correctly*;
its control says *this cell's answer would have been REJECTED had it been
wrong*. So a control creates, on the real cell, a reply the contract's
assertion must refuse -- a planted sentinel, a corrupted byte, a second
permission mode -- and asserts the refusal. ``tests/e2e/host/
test_shell_history_e2e.py::test_opting_in_still_records`` is the exemplar the
spec names and the shape every control here follows: pollute deliberately,
assert the instrument DETECTED it, restore, verify the restoration.

**EVERY CONTROL RUNS ON THE CELL IT VOUCHES FOR.** A control that passed on
``gnu`` says nothing about ``busybox-1.16.1``: the two run different shells
behind different transports, and an observable that moves on one can be inert
on the other. So a control lives in its contract's own module and is
parametrized by ``tests/conformance/conftest.py`` over the very same drawn
cells -- inheriting that module's ``applicable_cell`` domain, because a control
is only as applicable as the contract it is about. A module's
``expected_item_failure`` declaration names the item it breaks, so a control
beside a known failure is not marked and still has to pass.

**A CONTROL IS NOT A CONTRACT, AND THE ARTIFACT MUST NOT CONFUSE THE TWO.**
Both take ``resolved_cell``, so signature alone cannot tell them apart. The
:data:`CONTROL_MARK` marker is what does, in three places that would otherwise
each get it wrong:

* ``tests/_fixtures/support_matrix.py`` would file a control as an eighth
  matrix ROW (it discovers contracts by their ``resolved_cell`` parameter);
* ``tests/conformance/_observation.py`` would emit an observation record for
  it, with ``surface: null``, which the collator must refuse -- a control's
  result is evidence about the instrument and never about the host;
* a reader of the rendered page would have no way to tell which nodeids are
  the evidence and which are the thing being evidenced.

THE MARKER CARRIES THE SURFACE IT VOUCHES FOR, rather than a hand-written
table mapping one to the other. A table is a second copy of a fact the tree
already holds, and the copy that goes stale is the one nothing runs -- the
failure mode ``tests/conformance/_vocabulary.py`` records for its own table:
*a missing entry looks like a passing cell*. Here the declaration sits on the
control itself, and :func:`discover_controls` reads it back.

Not to be confused with :mod:`otto.testing.conformance`, which asserts that
pluggable BACKEND INTERFACES conform. This tree is about HOST CONTRACTS.
"""

import ast
import functools
from collections.abc import Awaitable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePath
from typing import TYPE_CHECKING, TypeVar

from otto.host.host import BaseHost
from otto.result import CommandResult
from otto.utils import Status
from tests._fixtures.paths import CHECKOUT_ROOT
from tests._fixtures.profiles import Cell
from tests.conformance._framing import assert_clean_output, remove_keeping_value
from tests.conformance._halves import ensure_mounted
from tests.conformance._resolved import ResolvedCell
from tests.conformance._vocabulary import Vocabulary, quoted

if TYPE_CHECKING:
    import pytest

_T = TypeVar("_T")

CONTROL_MARK = "positive_control"
"""The marker a positive control carries, with the surface id it vouches for.

Spelled ``@pytest.mark.positive_control("exec-exit-code")``. Registered in
``pyproject.toml`` like every other marker in this repository -- ``filterwarnings =
["error"]`` turns an unregistered one into a collection error, so the
registration is load-bearing rather than documentation.
"""

CONFORMANCE_ROOT = CHECKOUT_ROOT / "tests" / "conformance"


@dataclass(frozen=True)
class Control:
    """One positive control, and the matrix row it vouches for."""

    surface: str
    """The ``id`` of the surface (matrix row) whose observable this control moves."""

    nodeid: str
    """The control's pytest nodeid, WITHOUT its ``[cell]`` parametrization.

    Unparametrized because the mapping *surface -> control* is a property of
    the tree, while *which cell* a given verdict was controlled on is a
    property of a RUN. Collation pairs the two: the cell it writes names this
    contract's control parametrized on one of that profile's own cells.
    """


def mark_string_arguments(node: ast.expr, mark_name: str) -> "list[str] | None":
    """The string literals in a ``@pytest.mark.<mark_name>(...)`` decorator, in order.

    THE ONE READER of a literal pytest marker off source. Answers ``None`` when
    *node* is not that marker at all; an argument that is not a string literal
    is answered as ``""``, which every caller rejects loudly. Matches the
    ATTRIBUTE PATH and not merely the final name, so an unrelated
    ``@something.positive_control(...)`` is not read as this marker.
    :func:`mark_string_argument` is its one-argument wrapper; the ``entries``
    marker (``tests/conformance/_entry.py``) reads several.
    """
    if not isinstance(node, ast.Call):
        return None
    func = node.func
    if not (isinstance(func, ast.Attribute) and func.attr == mark_name):
        return None
    mark = func.value
    if not (isinstance(mark, ast.Attribute) and mark.attr == "mark"):
        return None
    if not (isinstance(mark.value, ast.Name) and mark.value.id == "pytest"):
        return None
    return [
        arg.value if isinstance(arg, ast.Constant) and isinstance(arg.value, str) else ""
        for arg in node.args
    ]


def mark_string_argument(node: ast.expr, mark_name: str) -> "str | None":
    """The single string literal in a ``@pytest.mark.<mark_name>("...")`` decorator.

    Answers ``None`` when *node* is not that marker at all, and the EMPTY
    STRING when it is that marker but its argument cannot be read from source
    (not exactly one string literal). The two are different answers and every
    caller distinguishes them: "not a control" and "a control whose surface
    this cannot see" must not collapse, because the second is a loud failure
    and the first is the ordinary case.

    A marker whose argument is computed puts its value somewhere an AST read
    cannot follow, and the honest answer to that is to fail the tree's
    cross-check rather than to guess.

    Shared with ``tests/conformance/_observable.py``, which reads a second
    marker of exactly this shape off the CONTRACTS; both go through
    :func:`mark_string_arguments`, so no two markers can disagree about what
    ``@pytest.mark.X("y")`` means.
    """
    arguments = mark_string_arguments(node, mark_name)
    if arguments is None:
        return None
    return arguments[0] if len(arguments) == 1 else ""


def _mark_surface(node: ast.expr) -> "str | None":
    """The surface id in a ``@pytest.mark.positive_control("...")`` decorator, or None."""
    return mark_string_argument(node, CONTROL_MARK)


def control_surface_of(node: "ast.FunctionDef | ast.AsyncFunctionDef") -> "str | None":
    """The surface *node* declares itself a positive control for, or None.

    ``None`` means "not a control at all", which is what
    ``tests/_fixtures/support_matrix.py`` reads to keep a control out of the
    matrix's surface rows. The empty string means "a control whose marker
    this cannot read", which is a loud failure there rather than a silent
    demotion to contract.
    """
    for decorator in node.decorator_list:
        surface = _mark_surface(decorator)
        if surface is not None:
            return surface
    return None


def walk_test_functions(
    path: Path,
) -> "Iterator[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef]]":
    """Every ``test*`` function *path* defines, as ``(nodeid, node)``, in source order.

    Walks classes too, so a future ``class TestX`` module is not silently
    dropped -- and a dropped module would REMOVE matrix rows rather than fail,
    which is the direction that goes unnoticed.

    Shared with ``tests/_fixtures/support_matrix.py``'s contract discovery
    rather than copied into it: the two walks answer opposite halves of one
    question ("is this a contract or a control?"), and two walkers that
    disagreed about what a test function is would put a test in both sets or
    neither.

    The file is read on every call and parsed once per distinct content
    (:func:`_parsed`), so an edit is always seen and an unchanged file is never
    parsed twice: the support-matrix tests ask thousands of times.
    """
    rel = path.relative_to(CHECKOUT_ROOT).as_posix()
    tree = _parsed(path.read_text(encoding="utf-8"), str(path))
    for nodeid, node, _classes in _walk_tree(tree, rel):
        yield nodeid, node


def _walk_tree(
    tree: ast.Module, rel: str
) -> "Iterator[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef, list[ast.ClassDef]]]":
    """Every ``test*`` function in *tree*, as ``(nodeid, node, enclosing classes)``.

    The one walk :func:`walk_test_functions` and :func:`mark_users` share;
    *rel* is the file's path as a nodeid spells it.
    """

    def visit(
        body: "list[ast.stmt]", prefix: str, classes: "list[ast.ClassDef]"
    ) -> "Iterator[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef, list[ast.ClassDef]]]":
        for node in body:
            if isinstance(node, ast.ClassDef):
                yield from visit(node.body, f"{prefix}{node.name}::", [*classes, node])
            elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name.startswith(
                "test"
            ):
                yield f"{rel}::{prefix}{node.name}", node, classes

    yield from visit(tree.body, "", [])


@functools.cache
def _parsed(source: str, filename: str) -> ast.Module:
    """*source* parsed once per distinct ``(source, filename)``; the tree is shared: read only.

    Keyed on the text itself, never on a file's mtime or size: a rewrite within
    one clock tick, or one that keeps the size, is still a different key.
    """
    return ast.parse(source, filename=filename)


def discover_controls() -> "list[Control]":
    """Every positive control the tree declares now, in file then source order.

    Read from the tree rather than tabulated, for the reason the module
    docstring gives. ``tests/unit/test_support_matrix.py`` asserts the set
    covers every surface exactly once, so a control deleted, renamed or
    pointed at a surface that no longer exists fails loudly instead of leaving
    a ``measured-ok`` cell citing a nodeid nothing collects.
    """
    return [
        Control(surface=surface, nodeid=nodeid)
        for path in sorted(CONFORMANCE_ROOT.glob("test_*.py"))
        for nodeid, node in walk_test_functions(path)
        if (surface := control_surface_of(node)) is not None
    ]


FRAME_LEAK_EXPECTED_MARK = "frame_leak_expected"
"""``@pytest.mark.frame_leak_expected("<reason>")``: a control leaking frame text on purpose."""

FRAME_LEAK_INJECTORS: "tuple[str, ...]" = (
    (
        "tests/conformance/test_frame_app_shell_contract.py"
        "::test_control_a_frame_in_an_application_shell_is_refused_and_seen_in_every_sink"
    ),
    (
        "tests/conformance/test_frame_app_shell_contract.py"
        "::test_control_a_frame_in_a_borrowed_sessions_shell_is_refused_and_seen_in_every_sink"
    ),
    (
        "tests/conformance/test_frame_contract.py"
        "::test_control_a_frame_in_output_is_refused_and_seen_in_every_sink"
    ),
    (
        "tests/conformance/test_frame_identity_contract.py"
        "::test_control_a_frame_printed_as_another_user_is_refused_and_seen_in_every_sink"
    ),
    (
        "tests/conformance/test_frame_login_contract.py"
        "::test_a_planted_marker_is_found_on_the_terminal_and_in_the_session_log"
    ),
    (
        "tests/conformance/test_frame_session_contract.py"
        "::test_control_a_frame_in_a_named_session_is_refused_and_seen_in_every_sink"
    ),
)
"""The nodeids of the controls allowed to carry :data:`FRAME_LEAK_EXPECTED_MARK`.

Each is a positive control that injects frame text into a sink to prove the
frame verdict can go red; ``tests/unit/test_conformance_frame_protocol.py``
pins the marker's users to exactly this list.
"""


def carries_mark(node: ast.AST, mark_name: str) -> bool:
    """Whether a ``pytest.mark.<mark_name>(...)`` call appears anywhere inside *node*.

    Anywhere, so a marker inside a list (a ``pytestmark``) or a parameter's
    ``marks=`` counts as well as a decorator; read through
    :func:`mark_string_arguments`, the one reader of a marker off source.
    """
    return any(mark_string_arguments(inner, mark_name) is not None for inner in ast.walk(node))


def _pytestmark_values(body: "list[ast.stmt]") -> "list[ast.expr]":
    """The values *body* assigns to ``pytestmark``, plainly or with an annotation."""
    values: "list[ast.expr]" = []
    for statement in body:
        if (
            isinstance(statement, ast.Assign)
            and any(
                isinstance(target, ast.Name) and target.id == "pytestmark"
                for target in statement.targets
            )
        ) or (
            isinstance(statement, ast.AnnAssign)
            and isinstance(statement.target, ast.Name)
            and statement.target.id == "pytestmark"
            and statement.value is not None
        ):
            values.append(statement.value)
    return values


def mark_users(tree: ast.Module, rel: str, mark_name: str) -> "list[str]":
    """Every test function in *tree* that carries ``pytest.mark.<mark_name>``, as nodeids.

    However the marker reaches it, as pytest would apply it: its own
    decorators (a ``pytest.param(..., marks=...)`` inside a ``parametrize``
    among them), an enclosing class's decorators or ``pytestmark``, or the
    module's ``pytestmark``. *rel* is the file's path as a nodeid spells it.
    """
    module = any(carries_mark(value, mark_name) for value in _pytestmark_values(tree.body))
    users = []
    for nodeid, node, classes in _walk_tree(tree, rel):
        inherited = module or any(
            carries_mark(decorator, mark_name)
            for cls in classes
            for decorator in [*cls.decorator_list, *_pytestmark_values(cls.body)]
        )
        if inherited or any(
            carries_mark(decorator, mark_name) for decorator in node.decorator_list
        ):
            users.append(nodeid)
    return users


def frame_leak_expected_users() -> "list[str]":
    """Every test carrying :data:`FRAME_LEAK_EXPECTED_MARK`, as nodeids, in order."""
    return [
        nodeid
        for path in sorted(CONFORMANCE_ROOT.glob("test_*.py"))
        for nodeid in mark_users(
            _parsed(path.read_text(encoding="utf-8"), str(path)),
            path.relative_to(CHECKOUT_ROOT).as_posix(),
            FRAME_LEAK_EXPECTED_MARK,
        )
    ]


def positive_control_for(surface: str) -> str:
    """The nodeid of the control that proves *surface*'s observable can go red.

    The interface collation consumes: a cell it writes ``measured-ok`` cites
    this, parametrized on one of that profile's own cells.

    RAISES on a surface with no control, and never answers a default. A
    default would be a ``measured-ok`` cell citing a plausible-looking nodeid
    that vouches for nothing, which is precisely the artifact §5 exists to
    refuse.
    """
    matches = [control for control in discover_controls() if control.surface == surface]
    if len(matches) != 1:
        raise KeyError(
            f"surface {surface!r} has {len(matches)} positive controls, not 1: "
            f"{[control.nodeid for control in matches]} -- a `measured-ok` cell for it "
            f"could not name the test that proves its observable can go red"
        )
    return matches[0].nodeid


def marks_a_positive_control(item: "pytest.Item") -> bool:
    """Whether *item* is a positive control rather than a contract.

    The RUNTIME half of :func:`control_surface_of`, which reads the same
    marker off the source. Both are needed and neither substitutes for the
    other: the AST read answers for a tree nobody has collected (the matrix's
    surface rows are derived without running anything), and this one answers
    inside a hook, where the source is not in hand.

    Read through ``get_closest_marker`` rather than by scanning
    ``own_markers``, so a control declared on a CLASS is seen the same way as
    one on a function.
    """
    return item.get_closest_marker(CONTROL_MARK) is not None


def control_surface_of_item(item: "pytest.Item") -> "str | None":
    """The surface *item* vouches for, read off its marker at RUN time.

    The runtime twin of :func:`control_surface_of`, and the reason it exists is
    the CONTROL RECORD (``tests/conformance/_observation.py``): a control's
    outcome never becomes a cell's verdict, but the collator must be able to
    ask *did the instrument for this surface actually prove itself on this very
    cell?* before writing ``measured-ok``. A record that could not name its
    surface would be unanswerable, so this reads the marker rather than
    guessing from the module the control happens to live in.

    ``None`` for an item that is not a control, and for a control whose marker
    carries no readable surface -- which
    ``tests/unit/test_support_matrix.py`` refuses in the tree, so the second
    case cannot reach a committed run.
    """
    marker = item.get_closest_marker(CONTROL_MARK)
    if marker is None or len(marker.args) != 1 or not isinstance(marker.args[0], str):
        return None
    return marker.args[0] or None


def remove_command(words: Vocabulary, path: Path) -> str:
    """The command that deletes *path* in *words*' userland: what removal sends and is judged by.

    The path is quoted, so a name with a space or a ``;`` is one word.
    """
    return words.remove_file_template.format(path=quoted(words, path))


def remove_dir_command(words: Vocabulary, path: PurePath) -> str:
    """The command that removes the empty directory *path* in *words*' userland."""
    return words.remove_dir_template.format(path=quoted(words, path))


async def captured(step: "Awaitable[_T]") -> "_T | Exception":
    """Await a clean-up *step*; answer its value, or the ``Exception`` it raised.

    The one rule for a clean-up that must not replace the failure already on its way
    out: every ``Exception`` is an answer, and cancellation (a ``BaseException``)
    propagates, as it must for a run that is being stopped.
    """
    try:
        return await step
    except Exception as error:  # noqa: BLE001 - a clean-up never raises what the body did not
        return error


async def _remove_one(
    host: BaseHost,
    command: str,
    removals: "list[tuple[CommandResult, str]]",
    *,
    sudo: bool,
) -> CommandResult:
    """One removal, the disk of a fresh FAT guest mounted first (it answers -2 until it is)."""
    await ensure_mounted(host)
    await remove_keeping_value(host, command, removals, on_run=True, sudo=sudo)
    return removals[-1][0]


async def removal_answers(
    host: BaseHost, commands: "dict[PurePath, str]", *, sudo: bool = False
) -> "dict[PurePath, CommandResult | BaseException]":
    """Issues each removal, elevated with *sudo*; answers what each gave back: its result,
    or the error it raised. Never raises. A frame in one's value is kept for the item as it
    is read (:func:`~tests.conformance._framing.remove_keeping_value`)."""
    answers: "dict[PurePath, CommandResult | BaseException]" = {}
    for path, command in commands.items():
        removals: "list[tuple[CommandResult, str]]" = []
        answers[path] = await captured(_remove_one(host, command, removals, sudo=sudo))
    return answers


def removal_succeeded(got: "CommandResult | BaseException") -> bool:
    """Whether a removal's answer (:func:`removal_answers`) says it succeeded: the one rule."""
    return isinstance(got, CommandResult) and got.is_ok


async def remove_each(
    host: BaseHost, commands: "dict[PurePath, str]", *, sudo: bool = False
) -> "list[PurePath]":
    """Issues each removal (:func:`removal_answers`); answers the paths whose removal raised
    or failed."""
    answers = await removal_answers(host, commands, sudo=sudo)
    return [path for path, got in answers.items() if not removal_succeeded(got)]


async def remove_all(
    host: BaseHost, resolved: ResolvedCell, paths: "Sequence[PurePath]"
) -> "list[PurePath]":
    """Removes the file at each of *paths*; never raises, and answers the paths not removed.

    A path with nothing at it is among those answered, so the answer is not a
    verdict on what is left; reading each path is.
    """
    words = resolved.vocabulary
    return await remove_each(host, {path: remove_command(words, Path(path)) for path in paths})


async def remove_dirs(
    host: BaseHost, resolved: ResolvedCell, paths: "Sequence[PurePath]"
) -> "list[PurePath]":
    """Removes the empty directory at each of *paths*, as :func:`remove_all` removes files."""
    words = resolved.vocabulary
    return await remove_each(host, {path: remove_dir_command(words, path) for path in paths})


async def remove_landed(host: BaseHost, words: Vocabulary, path: Path) -> "CommandResult":
    """Delete *path* on *host*, best-effort, and answer what the host said.

    THE HALF THAT MUST NEVER RAISE. It is called from a ``finally``, and an
    exception raised there REPLACES the one already on its way out -- so a
    control whose real failure was "the transfer never happened" would report
    "could not remove the file", blaming the cleanup for the defect. The
    verification is :func:`assert_bed_left_clean`, which the caller runs only
    on the path where nothing else went wrong.

    A FAILED PUT CAN STILL LEAVE A FILE: measured on the ``bed-busybox``
    ``nc`` cells, a put that failed left a ZERO-BYTE file behind on the
    guest. "The put failed" and "there is nothing to clean up" are different
    statements for any failing put, so the removal runs whatever the put did;
    a control that skipped it whenever the put failed would leave litter
    behind every such failure.

    An error the removal itself raises (the mount step, the session) is answered as a
    failed result, by the rule of :func:`captured`; cancellation propagates.
    """
    command = remove_command(words, path)

    async def remove() -> CommandResult:
        await ensure_mounted(host)
        return (await host.run(command)).only  # value judged by assert_bed_left_clean

    got = await captured(remove())
    if isinstance(got, CommandResult):
        return got
    # An error is an answer too, so a body that passed still fails on it, in
    # assert_bed_left_clean, and a body that failed keeps its own failure.
    return CommandResult(
        status=Status.Error,
        output=f"the removal raised {type(got).__name__}: {got}",
        command=command,
        retcode=-1,
    )


def assert_bed_left_clean(
    removed: "CommandResult", path: Path, cell: Cell, words: Vocabulary
) -> None:
    """Require :func:`remove_landed`'s attempt to have SUCCEEDED.

    Run on the success path only. The exemplar
    (``tests/e2e/host/test_shell_history_e2e.py::test_opting_in_still_records``)
    restores byte-for-byte and then VERIFIES the restoration; this is that
    verification, for a control whose "restore" is a delete.

    THE REMOVAL IS ITS OWN VERIFICATION, which is why the spelling is ``rm``
    and not ``rm -f``. MEASURED on the bed 2026-08-24: ``rm -f`` answers 0
    whether or not the file was there, so asserting on it could never fail --
    the guards-that-cannot-fail defect, in the cleanup. Plain ``rm`` and
    Zephyr's ``fs rm`` both answer non-zero for a file that is not there
    (``fs rm`` gives -8, ``Failed to remove <path> (-2)``) and 0 for one that
    is. So a success says two things at once: there WAS a file, and there is
    not one now.

    Its own message rather than pytest's introspected diff: this module is not
    one pytest rewrites assertions in, the same rule
    ``tests/conformance/_framing.py`` carries.
    """
    assert removed.is_ok, (
        f"{cell}: the control could not remove {path} it had put there -- "
        f"`{removed.command}` answered {removed.retcode} {removed.output!r}. "
        f"A control that leaves the bed dirtier than it found it is a control "
        f"that breaks the next run"
    )
    # The removal's value is judged here rather than in `remove_landed`, which
    # must never raise, against the command the test sent (`remove_command`).
    command = remove_command(words, path)
    assert_clean_output(removed.output, str(cell), command, read_back=words.status_read_back)
