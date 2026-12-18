"""The framing check judges marker text by the ids otto minted, not by its prefix.

A command may print ``__OTTO_`` text of its own; only a marker built from an id
the product minted (``SessionMarkers.for_session``) is the session's frame. The
same holds for the Zephyr ``retval`` read-back: only on a cell whose frame
types it, and only in its position (the last two lines, ``retval`` then a bare
integer), is it the frame's. otto's fixed tokens, which carry no id, are
refused wherever they are found.
"""

import ast
import contextlib
import dataclasses
import re
from pathlib import Path

import pytest

from otto.host._pty_relay import PID_MARK
from otto.host.command_frame import SessionMarkers
from otto.host.shell_liveness import new_session_id, probe_markers
from otto.result import CommandResult, NotRunResult, Results
from otto.utils import Status
from tests._fixtures.paths import CHECKOUT_ROOT
from tests._fixtures.profiles import Cell
from tests.conformance import _framing
from tests.conformance._frame_stimuli import minted_marker_case
from tests.conformance._framing import (
    clean,
    clean_each,
    clean_labelled,
    frame_hits,
    frame_text,
    framing_leak,
    ids_since,
    judge_removals,
    polluted,
    remove_keeping_value,
    take_injections,
    take_value_findings,
)
from tests.conformance._mints import SIZING_ID, mint_mark, watch_mints
from tests.conformance._resolved import ResolvedCell
from tests.conformance._vocabulary import POSIX, ZEPHYR_SHELLS


def _mint() -> SessionMarkers:
    return probe_markers()


def _resolved() -> ResolvedCell:
    """A resolved cell for a message's label; nothing here opens it."""
    return ResolvedCell(
        cell=Cell("scripted", "ssh", "transfer"),
        kind="scripted",
        open_host=contextlib.nullcontext,  # type: ignore[arg-type]
        remote_scratch=None,
        vocabulary=POSIX,
    )


def _id_of(markers: SessionMarkers) -> str:
    return markers.prefix.removeprefix("__OTTO_").removesuffix("_")


@pytest.fixture(autouse=True)
def _watched() -> None:
    watch_mints()


def test_a_minted_marker_in_output_is_a_leak() -> None:
    mark = mint_mark()
    markers = _mint()
    leak = framing_leak(f"a\n{markers.begin}\nb", "cmd", ids=ids_since(mark))
    assert leak is not None
    assert markers.begin in leak


def test_every_marker_field_of_a_minted_set_is_frame_text() -> None:
    mark = mint_mark()
    markers = _mint()
    ids = ids_since(mark)
    for field in dataclasses.fields(markers):
        text = getattr(markers, field.name)
        assert frame_text(f"x {text} y", ids) is not None, field.name


def test_frame_text_quotes_twenty_characters_each_side() -> None:
    mark = mint_mark()
    markers = _mint()
    found = frame_text("L" * 30 + markers.prefix + "R" * 30, ids_since(mark))
    assert found is not None
    assert "L" * 20 in found
    assert "L" * 21 not in found
    assert "R" * 20 in found
    assert "R" * 21 not in found


@pytest.mark.parametrize(
    "session_id",
    ["0123456789ab", "conformance_control", SIZING_ID],
    ids=["never-minted-hex", "non-hex", "all-zero"],
)
def test_marker_text_of_an_id_not_minted_since_the_mark_is_output(session_id: str) -> None:
    mark = mint_mark()
    SessionMarkers.for_session(session_id=SIZING_ID)
    output = f"__OTTO_{session_id}_BEGIN__"
    assert framing_leak(output, "cmd", ids=ids_since(mark)) is None


def test_an_id_minted_before_the_mark_is_output() -> None:
    earlier = _mint()
    mark = mint_mark()
    assert _id_of(earlier) not in ids_since(mark)
    assert framing_leak(earlier.begin, "cmd", ids=ids_since(mark)) is None


def test_the_sizing_id_is_never_an_id() -> None:
    SessionMarkers.for_session(session_id=SIZING_ID)
    assert SIZING_ID not in ids_since(0)


def test_retval_alone_on_a_line_is_output() -> None:
    assert framing_leak("a\nretval\nb", "help", ids=()) is None
    assert framing_leak("retval", "help", ids=()) is None


def test_retval_then_an_integer_last_is_a_leak_where_the_frame_reads_it_back() -> None:
    leak = framing_leak("a\nretval\n0", "help", ids=(), read_back="retval")
    assert leak is not None
    assert "retval" in leak


def test_retval_then_an_integer_is_output_where_the_frame_reads_no_status_back() -> None:
    assert framing_leak("a\nretval\n0", "help", ids=()) is None


def test_a_posix_command_printing_retval_then_zero_comes_back_clean() -> None:
    command = "printf 'retval\\n0\\n'"
    result = CommandResult(command=command, output="retval\n0", status=Status.Success, retcode=0)
    _framing.set_item_mark(mint_mark())
    try:
        assert clean(result, _resolved(), command) is result
    finally:
        _framing.set_item_mark(None)


@pytest.mark.parametrize(
    ("element", "read_back"),
    [("zephyr37_fat", "retval"), ("zephyr44_lfs", "retval"), ("zephyr27_fat", None)],
)
def test_a_zephyr_vocabulary_reads_its_status_back_as_its_frame_renders_it(
    element: str, read_back: "str | None"
) -> None:
    assert ZEPHYR_SHELLS[element].status_read_back == read_back


def test_a_posix_vocabulary_reads_no_status_back() -> None:
    assert POSIX.status_read_back is None


# --- otto's fixed tokens -----------------------------------------------------


def test_the_relay_pid_token_is_refused_in_a_value_whatever_the_ids() -> None:
    leak = framing_leak(f"{PID_MARK}4242\nhello", "cmd", ids=())
    assert leak is not None
    assert PID_MARK.strip() in leak


@pytest.mark.parametrize(
    "lookalike", ["__OTTO_PTY_RELAY__", "__OTTO_PTY_RELAY_PIDS", "OTTO_PTY_RELAY_PID"]
)
def test_a_lookalike_of_the_relay_token_is_output(lookalike: str) -> None:
    assert framing_leak(f"{lookalike} 1", "cmd", ids=()) is None


def test_every_marker_in_a_text_is_reported() -> None:
    mark = mint_mark()
    first, second = _mint(), _mint()
    text = f"{second.begin} and {first.end_prefix} and {PID_MARK}1 and {second.ready}"
    found = [marker for marker, _ in frame_hits(text, ids_since(mark))]
    assert found == [second.prefix, first.prefix, PID_MARK.strip()]


# --- value findings outlive the assertion ------------------------------------


def test_a_value_leak_is_recorded_for_the_item_before_it_raises() -> None:
    markers = _mint()
    _framing.set_item_mark(mint_mark() - 1)
    try:
        dirty = CommandResult(command="c", output=markers.begin, status=Status.Success, retcode=0)
        with pytest.raises(AssertionError, match="frame marker"):
            clean_labelled(dirty, "cell", "c")
        found = take_value_findings()
    finally:
        _framing.set_item_mark(None)
    assert [(f.place, f.marker) for f in found] == [("value", markers.prefix)]
    assert "`c`" in found[0].line


class _CleanupHost:
    """A host whose ``exec`` answers *output*: a cleanup value to keep."""

    name = "scripted"

    def __init__(self, output: str) -> None:
        self.output = output

    async def exec(self, command: str) -> CommandResult:
        return CommandResult(command=command, output=self.output, status=Status.Success, retcode=0)


@pytest.mark.asyncio
async def test_a_kept_cleanup_value_is_recorded_at_once_and_judged_again_after_the_body() -> None:
    markers = _mint()
    removals: "list[tuple[CommandResult, str]]" = []
    _framing.set_item_mark(mint_mark() - 1)
    try:
        await remove_keeping_value(_CleanupHost(markers.begin), "rm -f x", removals)  # type: ignore[arg-type]
        found = take_value_findings()
        with pytest.raises(AssertionError, match="frame marker"):
            judge_removals(removals, "cell")
        assert take_value_findings() == [], "judged once, recorded once"
    finally:
        _framing.set_item_mark(None)
    assert [(f.place, f.marker) for f in found] == [("value", markers.prefix)]


def test_the_control_plant_declares_its_own_marker() -> None:
    _framing.set_item_mark(mint_mark())
    try:
        case = minted_marker_case(POSIX)
        injected = take_injections()
    finally:
        _framing.set_item_mark(None)
    assert len(injected) == 1
    (marker,) = injected
    assert marker in case.command


def test_an_integer_alone_is_output() -> None:
    assert framing_leak("42", "help", ids=()) is None
    assert framing_leak("a\n42", "help", ids=()) is None


def test_two_watch_calls_record_one_entry_per_mint() -> None:
    watch_mints()
    watch_mints()
    mark = mint_mark()
    markers = _mint()
    assert mint_mark() == mark + 1
    assert ids_since(mark) == {_id_of(markers)}


def test_the_product_value_is_untouched() -> None:
    session_id = new_session_id()
    watched = SessionMarkers.for_session(session_id=session_id)
    assert watched.begin == f"__OTTO_{session_id}_BEGIN__"
    assert isinstance(watched, SessionMarkers)


def test_without_ids_the_check_uses_the_current_item_mark() -> None:
    before = _mint()
    _framing.set_item_mark(mint_mark())
    try:
        after = _mint()
        assert framing_leak(before.begin, "cmd") is None
        assert framing_leak(after.begin, "cmd") is not None
    finally:
        _framing.set_item_mark(None)
    assert framing_leak(before.begin, "cmd") is not None


def test_clean_each_names_the_entry_that_carries_a_frame() -> None:
    mark = mint_mark()
    markers = _mint()
    ok = CommandResult(command="a", output="1", status=Status.Success, retcode=0)
    dirty = CommandResult(
        command="b", output=f"2\n{markers.begin}", status=Status.Success, retcode=0
    )
    results = Results.collect(items=[ok, dirty])
    resolved = _resolved()
    _framing.set_item_mark(mark)
    try:
        assert clean_each(Results.collect(items=[ok]), resolved, ["a"]) is not None
        with pytest.raises(AssertionError, match="`issued-b`"):
            clean_each(results, resolved, ["issued-a", "issued-b"])
        # A sequence that stopped short is the sequence contract's to report.
        assert clean_each(Results.collect(items=[ok]), resolved, ["a", "b"]) is not None
    finally:
        _framing.set_item_mark(None)


def test_clean_passes_a_dry_run_result_through() -> None:
    declined = NotRunResult(status=Status.Success, command="touch x", host_name="h")
    assert clean_labelled(declined, "cell", "touch x") is declined


def test_the_check_refuses_to_judge_without_the_watch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_framing, "watching", lambda: False)
    with pytest.raises(AssertionError, match="watch_mints"):
        framing_leak("x", "cmd")
    assert framing_leak("x", "cmd", ids=()) is None


def test_the_watch_keeps_the_product_signature() -> None:
    product = SessionMarkers.__dict__["for_session"].__func__
    assert product.__name__ == "for_session"
    assert product.__wrapped__.__qualname__ == "SessionMarkers.for_session"


def test_polluted_inserts_a_minted_begin_line() -> None:
    mark = mint_mark()
    markers = _mint()
    result = CommandResult(command="c", output="a\nb", status=Status.Success, retcode=0)
    dirty = polluted(result, ids_since(mark))
    assert markers.begin in dirty.output
    assert result.output == "a\nb"
    assert framing_leak(dirty.output, "c", ids=ids_since(mark)) is not None


# --- the routing pin ---------------------------------------------------------

_CONFORMANCE = CHECKOUT_ROOT / "tests" / "conformance"
#: Methods whose awaited call returns a command's value.
_VALUE_METHODS = {"run", "exec", "cmd"}
#: Functions whose awaited call returns a command's value (``otto.host.host``).
_VALUE_FUNCTIONS = {"exec_own", "run_own"}
#: The calls that judge a value they wrap (``tests/conformance/_framing.py``).
_ROUTES = {"clean", "clean_each", "clean_labelled"}
#: The calls that judge a value's text (``tests/conformance/_framing.py``).
_JUDGES = {"framing_leak", "value_findings", "_judged", "_judged_output", "assert_clean_output"}
_JUDGES |= _ROUTES
_JUDGED = re.compile(r"#\s*value judged by (\w+)")


def _functions_calling_framing_leak(trees: "dict[Path, ast.Module]") -> "set[str]":
    names = set()
    for tree in trees.values():
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for inner in ast.walk(node):
                    if (
                        isinstance(inner, ast.Call)
                        and isinstance(inner.func, ast.Name)
                        and inner.func.id in _JUDGES
                    ):
                        names.add(node.name)
    return names


def _is_value_call(node: ast.AST) -> bool:
    if not (isinstance(node, ast.Await) and isinstance(node.value, ast.Call)):
        return False
    func = node.value.func
    if isinstance(func, ast.Attribute):
        return func.attr in _VALUE_METHODS
    return isinstance(func, ast.Name) and func.id in _VALUE_FUNCTIONS


def _value_calls_outside_clean(path: Path, tree: ast.Module) -> "list[tuple[str, int, str]]":
    """Every awaited command value in *path* that no route wraps, outside ``_entry.issue``."""
    lines = path.read_text().splitlines()
    found = []

    def visit(node: ast.AST, func: str, inside_clean: bool) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name == "issue" and path.name == "_entry.py":
                return
            func = node.name
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in _ROUTES
        ):
            inside_clean = True
        if _is_value_call(node) and not inside_clean:
            found.append((func, node.lineno, lines[node.lineno - 1]))
        for child in ast.iter_child_nodes(node):
            visit(child, func, inside_clean)

    visit(tree, "<module>", False)
    return found


def test_every_command_value_in_the_suite_is_judged_by_the_framing_check() -> None:
    """A value read anywhere in the suite outside ``issue`` goes through a route or names its judge.

    ``issue`` judges every value it returns (pinned by the lie matrix in
    ``tests/unit/test_conformance_bed.py``); a module that calls a handle's
    ``run``, ``exec``, an app shell's ``cmd`` or ``exec_own`` itself would
    otherwise read a value no framing check ever saw.
    """
    trees = {path: ast.parse(path.read_text()) for path in sorted(_CONFORMANCE.glob("*.py"))}
    judges = _functions_calling_framing_leak(trees)
    unjudged = []
    for path, tree in trees.items():
        for func, lineno, line in _value_calls_outside_clean(path, tree):
            named = _JUDGED.search(line)
            if named:
                assert named.group(1) in judges, (
                    f"{path.name}:{lineno} names {named.group(1)} as its judge, which "
                    f"never calls framing_leak"
                )
                continue
            unjudged.append((path.name, func, line.strip()))
    assert not unjudged, f"command values no framing check sees: {unjudged}"


def test_the_pin_sees_an_unrouted_value(tmp_path: Path) -> None:
    """The scan finds a bare read, a read through ``exec_own``, and skips a routed one."""
    source = tmp_path / "sample.py"
    source.write_text(
        "async def f(host):\n"
        "    a = await host.run('x')\n"
        "    b = await exec_own(host, 'y')\n"
        "    c = clean_labelled(await host.exec('z'), 'l', 'z')\n"
    )
    found = _value_calls_outside_clean(source, ast.parse(source.read_text()))
    assert [lineno for _, lineno, _ in found] == [2, 3]


@pytest.mark.asyncio
async def test_busybox_probe_rejects_a_leaked_frame_and_closes(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from tests.conformance._busybox_accel import _probe_output

    host = SimpleNamespace(close=AsyncMock())
    monkeypatch.setattr("tests._fixtures.labdata.make_host", lambda *args, **kwargs: host)
    result = SimpleNamespace(is_ok=True, output=_mint().begin)
    monkeypatch.setattr("otto.host.host.exec_own", AsyncMock(return_value=result))
    with pytest.raises(ValueError, match="frame marker"):
        await _probe_output("probe")
    host.close.assert_awaited_once()
