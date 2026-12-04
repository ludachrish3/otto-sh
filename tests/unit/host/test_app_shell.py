"""Unit tests for the AppShell parse engine (Task 12).

Covers ``Parsed`` and the ``parse_one`` / ``parse_all`` / ``apply_parse``
functions in :mod:`otto.host.app_shell`:

* class-definition-time guards (compiled ``pattern`` required; the pattern's
  named groups must be a subset of the model's fields and a superset of its
  required fields — pattern/model drift is impossible);
* regex-driven type conversion via pydantic;
* the three ``parse=`` forms (single model / ``list[Model]`` / callable escape
  hatch);
* nested region-recursion: a field typed as another ``Parsed`` (or
  ``list[Sub]`` / ``Sub | None``) is parsed from the region its group captured.

The nested ``Row``/``Table``/``QueryStats``/``Select`` models are taken
verbatim from spec §9 and exercised against a representative mysql ``SELECT``
output block.
"""

import asyncio
import re
from typing import get_origin
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import ValidationError
from typing_extensions import override

from otto.host import app_shell as app_shell_mod
from otto.host.app_shell import (
    AppShell,
    AppShellActiveError,
    AppShellExitedError,
    AppShellLaunchError,
    AppShellTimeoutError,
    Parsed,
    ParseMismatch,
    _parse_region,
    _parsed_reader,
    apply_parse,
    parse_all,
    parse_one,
)
from otto.host.command_frame import RECOVER_SUFFIX, BashFrame
from otto.host.errors import UntypableCommandError
from otto.host.host import BaseHost
from otto.logger.mode import LogMode
from otto.result import CommandNotRunError, ShellResult
from otto.utils import Status
from tests._fixtures import class_only_issubclass
from tests._fixtures.dialect_shell import DialectShell, DialectStreamSession
from tests._fixtures.fake_shell import end_record, parse_bash_frame, probe_marker
from tests.conftest import active_context
from tests.unit.host._sessions import (
    RecordingHostSession,
    Unbracketed,
    app_session,
    confirms_fail_fast,
)


class Kv(Parsed):
    """``key=number`` pair — the workhorse fixture for the flat-parse tests."""

    pattern = re.compile(r"(?P<key>\w+)=(?P<n>\d+)")
    key: str
    n: int


class IntN(Parsed):
    """Regex captures ``\\S+`` into an ``int`` field.

    The pattern matches non-numeric text (``n=abc``) so the regex succeeds but
    pydantic's type conversion fails — the fixture for the "matched but
    validation failed is a *data* problem" contract (spec §10 / I-1).
    """

    pattern = re.compile(r"n=(?P<n>\S+)")
    n: int


# --------------------------------------------------------------------------- #
# class-definition-time guards
# --------------------------------------------------------------------------- #
def test_parsed_requires_pattern():
    with pytest.raises(TypeError, match="pattern"):

        class NoPattern(Parsed):
            x: int


def test_parsed_group_field_drift_is_class_def_error():
    with pytest.raises(TypeError, match="named groups"):

        class Drift(Parsed):
            pattern = re.compile(r"(?P<typo>\d+)")
            x: int


def test_parsed_required_field_without_group_is_class_def_error():
    with pytest.raises(TypeError, match="required fields"):

        class Missing(Parsed):
            pattern = re.compile(r"(?P<key>\w+)")
            key: str
            n: int  # required, but no (?P<n>...) group -> drift the other way


def test_parsed_list_of_non_parsed_field_is_class_def_error():
    # A `list[X]` field is meaningful only as "finditer the sub-model's pattern
    # over the region" -> X must be a Parsed subclass. `list[int]` has no
    # sub-pattern; reject it LOUDLY at class-definition time (M12-1) so I-1's
    # runtime ValidationError->ParseMismatch wrap can't silently downgrade this
    # authoring error to a quiet failed result.
    with pytest.raises(TypeError, match=r"nums.*Parsed subclass"):

        class BadList(Parsed):
            pattern = re.compile(r"(?P<nums>[\d ]+)")
            nums: list[int]


def test_parsed_list_of_parsed_field_is_allowed():
    # Regression guard: a legitimate nested list (element IS a Parsed subclass)
    # is unaffected by the M12-1 rejection.
    class Container(Parsed):
        pattern = re.compile(r"(?P<items>(?:\w+=\d+\s*)+)")
        items: list[Kv]

    assert Container.model_fields["items"].annotation == list[Kv]


# --------------------------------------------------------------------------- #
# parse_one — single search + pydantic conversion
# --------------------------------------------------------------------------- #
def test_parse_one_converts_types():
    result = parse_one(Kv, text="a=5")
    assert isinstance(result, Kv)
    assert result.key == "a"
    assert result.n == 5  # str "5" -> int 5 via pydantic
    assert isinstance(result.n, int)


def test_parse_one_mismatch_raises():
    with pytest.raises(ParseMismatch) as excinfo:
        parse_one(Kv, text="nothing to match here")
    # The offending pattern is surfaced (repr'd) in the message for debugging.
    assert repr(Kv.pattern.pattern) in str(excinfo.value)


def test_matched_but_validation_fails_is_parse_mismatch_not_validation_error():
    # The regex MATCHES ("n=abc") but pydantic cannot convert "abc" to int.
    # Per spec §10 that is a DATA problem, not a state problem: it must surface
    # as ParseMismatch (which cmd catches), NOT as a raw pydantic
    # ValidationError leaking through parse_one/apply_parse.
    with pytest.raises(ParseMismatch) as excinfo:
        parse_one(IntN, text="n=abc")
    assert not isinstance(excinfo.value, ValidationError)
    # The model name is named so the author can find the offending model.
    assert "IntN" in str(excinfo.value)
    # Same path through apply_parse's single-model dispatch.
    with pytest.raises(ParseMismatch):
        apply_parse(IntN, text="n=abc")


# --------------------------------------------------------------------------- #
# parse_all — finditer over the whole text
# --------------------------------------------------------------------------- #
def test_parse_all_returns_one_per_match():
    rows = parse_all(Kv, "a=1 b=2 c=3")
    assert [(r.key, r.n) for r in rows] == [("a", 1), ("b", 2), ("c", 3)]


def test_parse_all_empty_is_valid():
    # No match anywhere -> the empty list is a valid "zero rows" answer,
    # NOT a mismatch.
    assert parse_all(Kv, "no key value pairs present") == []


# --------------------------------------------------------------------------- #
# optional groups -> None
# --------------------------------------------------------------------------- #
def test_optional_group_maps_to_none():
    class Opt(Parsed):
        pattern = re.compile(r"x(?P<opt>\d+)?")
        opt: str | None = None

    # "x" matches but the optional group never participates -> None.
    assert parse_one(Opt, text="x").opt is None
    # When it does participate the group text flows through pydantic.
    assert parse_one(Opt, text="x42").opt == "42"


# --------------------------------------------------------------------------- #
# nested region-recursion — the spec §9 mysql SELECT example (verbatim models)
# --------------------------------------------------------------------------- #
class Row(Parsed):
    pattern = re.compile(r"^\|(?P<cells>.+)\|$", re.MULTILINE)
    cells: str  # or one named group per column


class Table(Parsed):
    pattern = re.compile(r"(?P<rows>(?:^\|.+\|$\n?)+)", re.MULTILINE)
    rows: list[Row]


class QueryStats(Parsed):
    pattern = re.compile(r"(?P<count>\d+) rows? in set \((?P<seconds>[\d.]+) sec\)")
    count: int
    seconds: float


class Select(Parsed):
    pattern = re.compile(
        r"(?P<table>^\+-[\s\S]+?^\+-[^\n]*$)\s*(?P<stats>\d+ rows? in set[^\n]*)",
        re.MULTILINE,
    )
    table: Table
    stats: QueryStats


# A representative mysql SELECT block: a `+--+` bordered table with exactly
# five `| ... |` data rows followed by the stats line. It is deliberately
# header-less: the verbatim ``Table`` pattern greedily captures the *first*
# contiguous run of pipe-lines, so a column header separated from the data by
# a `+--+` border rule would be captured instead of the rows. Keeping the five
# data rows as the sole pipe-run matches the spec's own annotation that
# ``result.parsed.table.rows[0]`` is a *data* row (Alice), not a header.
SELECT_OUTPUT = (
    "+----+---------+-------------+\n"
    "|  1 | Alice   | Engineering |\n"
    "|  2 | Bob     | Sales       |\n"
    "|  3 | Carol   | Marketing   |\n"
    "|  4 | Dave    | Engineering |\n"
    "|  5 | Eve     | Support     |\n"
    "+----+---------+-------------+\n"
    "5 rows in set (0.00 sec)"
)


def test_nested_select_example():
    value = apply_parse(Select, text=SELECT_OUTPUT)

    assert isinstance(value, Select)
    # trailing stats line parsed by QueryStats' own pattern over its region
    assert value.stats.count == 5
    assert value.stats.seconds == 0.0
    # the table -> rows region recursed all the way down to five Row objects
    assert len(value.table.rows) == 5
    assert all(isinstance(r, Row) for r in value.table.rows)
    # rows[0] is the first *data* row, not a header
    assert "Alice" in value.table.rows[0].cells


# --------------------------------------------------------------------------- #
# apply_parse dispatch — list form and callable escape hatch
# --------------------------------------------------------------------------- #
def test_apply_parse_list_form():
    rows = apply_parse(list[Kv], text="a=1 b=2")
    assert [(r.key, r.n) for r in rows] == [("a", 1), ("b", 2)]


def test_apply_parse_single_model_form():
    value = apply_parse(Kv, text="a=7")
    assert isinstance(value, Kv)
    assert value.n == 7


def test_apply_parse_callable_form():
    assert apply_parse(str.upper, text="x") == "X"


def test_apply_parse_callable_exception_is_wrapped():
    def boom(_text: str) -> str:
        raise RuntimeError("callable blew up")

    with pytest.raises(ParseMismatch, match="callable blew up"):
        apply_parse(boom, text="anything")


def test_apply_parse_callable_exception_names_its_type():
    # M12-2: the wrapped message must name the exception TYPE, so a bare
    # KeyError('x') reports "KeyError: 'x'" rather than the opaque "'x'".
    def boom(_text: str) -> str:
        raise KeyError("x")

    with pytest.raises(ParseMismatch, match="KeyError") as excinfo:
        apply_parse(boom, text="anything")
    assert "KeyError" in str(excinfo.value)


@pytest.mark.parametrize("strict", [False, True], ids=["builtin", "class-only"])
@pytest.mark.parametrize("spec", [dict[str, int], tuple[int, ...]], ids=["dict", "tuple"])
def test_a_generic_parse_spec_is_no_parsed_model(monkeypatch, spec, strict):
    """A non-list generic alias is no ``Parsed`` spec: it is the callable escape hatch (#1249).

    ``class-only`` holds ``issubclass`` to pydantic-before-2.11's rule, so on
    Python 3.10 this fails whatever pydantic is installed unless the origin
    is read first; ``builtin`` is the installed pydantic's own answer.
    """
    class_only_issubclass.install(monkeypatch, strict=strict)
    assert _parsed_reader(spec) is None
    assert _parse_region(spec, "a") == "a"
    if get_origin(spec) is dict:
        with pytest.raises(ParseMismatch, match="ValueError"):
            apply_parse(spec, text="a")
    else:
        assert apply_parse(spec, text="ab") == ("a", "b")


def test_apply_parse_list_of_non_parsed_is_type_error():
    # list[...] is reserved for list[Parsed]; a scalar element is a misuse.
    with pytest.raises(TypeError, match="Parsed subclass"):
        apply_parse(list[str], text="a=1")


def test_apply_parse_unsupported_spec_is_type_error():
    # Not a Parsed subclass, not list[Parsed], not callable -> rejected.
    with pytest.raises(TypeError, match="unsupported parse spec"):
        apply_parse(42, text="anything")


# =========================================================================== #
# AppShell core + session locking (Task 13)
# =========================================================================== #
#
# The AppShell tests drive a REAL HostSession over a real ShellSession whose
# console is the shared dialect fake (tests/_fixtures/dialect_shell.py): the
# fake answers the app's launch line with its prompt, the quit line and the
# recovery probes as bash would, and the lock, the framing and the recovery
# are the product's own.


class DemoShell(AppShell):
    """Minimal AppShell fixture: mysql-like launch/prompt/quit."""

    launch = "mysql"
    prompt = re.compile(r"mysql> \Z")
    quit_cmd = "quit"


async def _demo(
    *, command_frame=None, **shell_kw
) -> tuple[RecordingHostSession, DialectStreamSession]:
    """Build a (recording handle, inner session) pair over a mysql-like fake shell.

    *shell_kw* is laid over the default shell's arguments.
    """
    kw = {
        "app_launch": "mysql\n",
        "app_prompt": "mysql> ",
        "app_quit": "quit\n",
        "app_dies_on_interrupt": True,
        **shell_kw,
    }
    session_kw = {} if command_frame is None else {"command_frame": command_frame}
    handle, inner, _commands, _outputs = await app_session(DialectShell(**kw), **session_kw)
    return handle, inner


def _writes(inner: DialectStreamSession) -> list[str]:
    return inner.shell.writes


def _launch_writes(writes: list[str], launch: str = "mysql") -> list[int]:
    """Return the indexes of the writes that frame *launch*."""
    return [
        i
        for i, w in enumerate(writes)
        if (f := parse_bash_frame(w)) is not None and f.cmd == launch
    ]


def _is_recovery_probe(write: str) -> bool:
    marker = probe_marker(write)
    return marker is not None and marker.endswith(RECOVER_SUFFIX)


def _recovery_probes(inner: DialectStreamSession) -> list[str]:
    return [w for w in _writes(inner) if _is_recovery_probe(w)]


# --------------------------------------------------------------------------- #
# class-definition-time guards
# --------------------------------------------------------------------------- #
def test_appshell_requires_launch():
    with pytest.raises(TypeError, match="launch"):

        class NoLaunch(AppShell):
            prompt = re.compile(r">>> ")


def test_appshell_requires_prompt():
    with pytest.raises(TypeError, match="prompt"):

        class NoPrompt(AppShell):
            launch = "python3"


def test_appshell_normalizes_str_prompt_to_pattern():
    class StrPrompt(AppShell):
        launch = "python3"
        prompt = r">>> \Z"

    assert isinstance(StrPrompt.prompt, re.Pattern)
    assert StrPrompt.prompt.pattern == r">>> \Z"


def test_appshell_subclass_inherits_launch_and_prompt():
    # A sub-subclass that redefines nothing inherits the (already-compiled)
    # ClassVars without re-tripping the class-def guard.
    class Child(DemoShell):
        quit_cmd = "\\q"

    assert Child.launch == "mysql"
    assert isinstance(Child.prompt, re.Pattern)


# --------------------------------------------------------------------------- #
# attach — launch, yield instance, quit + recover + unlock on exit
# --------------------------------------------------------------------------- #
class _OwnFrame(BashFrame):
    """A bash frame re-spelling ``frame`` under BashFrame's inherited True."""

    type_name = "own-frame"

    @override
    def frame(self, cmd, *, m):
        return super().frame(cmd, m=m)


@pytest.mark.asyncio
@pytest.mark.parametrize("restated", [False, True], ids=["inherited", "restated"])
async def test_a_frame_override_launches_bare_unless_it_restates_true(restated):
    frame = (
        type("Own", (_OwnFrame,), {"reads_frame_before_running": True})()
        if restated
        else _OwnFrame()
    )
    session, inner = await _demo(command_frame=frame)
    async with DemoShell.attach(session):
        pass
    writes = _writes(inner)
    assert len(_launch_writes(writes)) == int(restated)
    assert ("mysql\n" in writes) is not restated


@pytest.mark.asyncio
async def test_attach_launches_yields_and_cleans_up():
    session, inner = await _demo()
    async with DemoShell.attach(session) as shell:
        assert isinstance(shell, DemoShell)
        # The lock is held: the underlying session names this shell.
        assert inner._app_shell is shell

    # Launch framed, then quit, then the recovery probe, in order.
    writes = _writes(inner)
    frame = BashFrame().frame("mysql", m=inner.markers)
    launch_at, quit_at = writes.index(frame), writes.index("quit\n")
    assert launch_at < quit_at
    assert writes.count(frame) == writes.count("quit\n") == 1
    assert len(_launch_writes(writes)) == 1
    assert any(_is_recovery_probe(w) for w in writes[quit_at + 1 :])
    # The graceful path confirmed the POSIX shell is back (confirm-only, no
    # interrupt — sending Ctrl+C/SIGINT here can race the app's own exit).
    assert "\x03" not in writes
    assert inner.alive
    assert not inner._needs_recovery
    # Lock always released on exit.
    assert inner._app_shell is None


# --------------------------------------------------------------------------- #
# session locking — run()/run_cmd blocked while attached
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_run_blocked_while_attached_names_shell_class():
    session, inner = await _demo()
    async with DemoShell.attach(session):
        # Raw run_cmd on the locked ShellSession is rejected, naming the shell.
        with pytest.raises(AppShellActiveError, match="DemoShell"):
            await inner.run_cmd(cmd="ls -la")
        # And through the HostSession.run delegation too.
        with pytest.raises(AppShellActiveError, match="DemoShell"):
            await session.run("whoami")
    # Once the shell exits the lock is gone; the guard no longer fires.
    assert inner._app_shell is None


@pytest.mark.asyncio
async def test_run_cmd_guard_is_passthrough_when_unlocked():
    _session, inner = await _demo()  # _app_shell defaults to None
    # With no shell attached the guard must not fire — the command runs.
    assert (await inner.run_cmd(cmd="ls")).output == "bash:ls"


@pytest.mark.asyncio
async def test_nested_attach_raises_without_disturbing_first_lock():
    session, inner = await _demo()
    async with DemoShell.attach(session) as first:
        with pytest.raises(AppShellActiveError, match="DemoShell"):
            async with DemoShell.attach(session):
                pass
        # The first shell still owns the lock; the failed nested attach did not
        # clear it or run recovery.
        assert inner._app_shell is first
        assert not _recovery_probes(inner)
    assert inner._app_shell is None


# --------------------------------------------------------------------------- #
# cmd — echo + prompt stripping, parse dispatch, parse-mismatch semantics
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_cmd_strips_echo_and_prompt():
    session, _inner = await _demo(app_replies={"SELECT 1\n": "SELECT 1\n1\n"})
    async with DemoShell.attach(session) as shell:
        result = await shell.cmd("SELECT 1")

    assert isinstance(result, ShellResult)
    assert result.status is Status.Success
    assert result.command == "SELECT 1"
    # Echoed "SELECT 1" line and trailing "mysql> " prompt removed.
    assert result.output == "1\n"
    assert result.output == "1\n"


@pytest.mark.asyncio
async def test_cmd_handles_echo_off_apps():
    # No echoed command line — only the output and the prompt.
    session, _inner = await _demo(app_replies={"SELECT 42\n": "42\n"})
    async with DemoShell.attach(session) as shell:
        result = await shell.cmd("SELECT 42")
    assert result.output == "42\n"


@pytest.mark.asyncio
async def test_cmd_strips_ansi_sequences():
    session, _inner = await _demo(app_replies={"SELECT 1\n": "SELECT 1\n\x1b[32mgreen\x1b[0m\n"})
    async with DemoShell.attach(session) as shell:
        result = await shell.cmd("SELECT 1")
    assert result.output == "green\n"


@pytest.mark.asyncio
async def test_cmd_with_parse_returns_typed_value():
    session, _inner = await _demo(app_replies={"SELECT 1\n": "SELECT 1\na=5\n"})
    async with DemoShell.attach(session) as shell:
        result = await shell.cmd("SELECT 1", parse=Kv)
    assert result.status is Status.Success
    assert isinstance(result.parsed, Kv)
    assert (result.parsed.key, result.parsed.n) == ("a", 5)
    assert result.output == "a=5\n"


@pytest.mark.asyncio
async def test_cmd_parse_mismatch_is_failed_result_not_exception():
    session, _inner = await _demo(app_replies={"SELECT 1\n": "SELECT 1\nnope\n"})
    async with DemoShell.attach(session) as shell:
        result = await shell.cmd("SELECT 1", parse=Kv)
    # A parse mismatch is a DATA problem: failed ShellResult, not a raise.
    assert result.status is Status.Failed
    assert result.parsed is None
    assert result.msg  # names what didn't match
    # Output is preserved for debugging.
    assert result.output == "nope\n"


@pytest.mark.asyncio
async def test_cmd_type_conversion_failure_is_failed_result_not_exception():
    # Spec §10 contract: the regex MATCHES ("n=abc") but pydantic can't convert
    # "abc" to int. Because it's a DATA problem, cmd(parse=Model) must return a
    # failed ShellResult end-to-end (output preserved) rather than letting a
    # pydantic ValidationError escape.
    session, _inner = await _demo(app_replies={"SELECT 1\n": "SELECT 1\nn=abc\n"})
    async with DemoShell.attach(session) as shell:
        result = await shell.cmd("SELECT 1", parse=IntN)
    assert result.status is Status.Failed
    assert result.parsed is None
    assert result.msg  # names the model that matched but failed validation
    assert "IntN" in result.msg
    # Output is preserved for debugging even though validation failed.
    assert result.output == "n=abc\n"


# --------------------------------------------------------------------------- #
# failure semantics — prompt timeout raises; state handled on unwind
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_launch_timeout_stops_the_session_at_once_and_unlocks():
    # The launch prompt never arrives -> AppShellTimeoutError from _enter,
    # the launch step having already interrupted the app and recovered.
    session, inner = await _demo(app_prompt="wrong> ")
    with pytest.raises(AppShellTimeoutError):
        async with DemoShell.attach(session):
            pytest.fail("body must not run when launch times out")
    writes = _writes(inner)
    interrupt_at = writes.index("\x03")
    assert any(_is_recovery_probe(w) for w in writes[interrupt_at + 1 :])
    assert inner.alive
    assert not inner._needs_recovery
    assert inner._app_shell is None
    # No stale end record of the interrupted launch frame reaches a later run.
    assert (await session.run("echo one")).only.output == "bash:echo one"
    assert (await session.run("echo two")).only.output == "bash:echo two"


@pytest.mark.asyncio
async def test_a_launch_cancelled_while_it_waits_releases_the_lock():
    session, inner = await _demo(app_prompt="wrong> ")

    async def attach() -> None:
        async with DemoShell.attach(session, timeout=60.0):
            pytest.fail("the body must not run")

    task = asyncio.create_task(attach())
    for _ in range(1000):  # until the launch frame is typed and its read is waiting
        if _launch_writes(_writes(inner)):
            break
        await asyncio.sleep(0)
    await asyncio.sleep(0.05)
    assert _launch_writes(_writes(inner))
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert inner._app_shell is None
    assert inner.alive
    await _two_exact_runs(session)


@pytest.mark.asyncio
async def test_a_launch_cancelled_whose_app_survives_its_stop_leaves_the_session_dead(
    monkeypatch,
):
    confirms_fail_fast(monkeypatch)
    session, inner = await _demo(app_prompt="wrong> ", app_dies_on_interrupt=False)

    async def attach() -> None:
        async with DemoShell.attach(session, timeout=60.0):
            pytest.fail("the body must not run")

    task = asyncio.create_task(attach())
    for _ in range(1000):  # until the launch frame is typed and its read is waiting
        if _launch_writes(_writes(inner)):
            break
        await asyncio.sleep(0)
    await asyncio.sleep(0.05)
    assert _launch_writes(_writes(inner))
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert inner._app_shell is None
    assert not inner.alive
    await _refused(session)


@pytest.mark.asyncio
async def test_non_timeout_launch_failure_releases_lock():
    # A dead transport during launch is NOT a timeout: the real error must
    # surface and the lock must be released (else run() is wrongly blocked).
    session, inner = await _demo()
    inner.lose_transport()
    with pytest.raises(asyncio.IncompleteReadError) as caught:
        async with DemoShell.attach(session):
            pass
    assert not isinstance(caught.value, AppShellLaunchError)
    assert inner._app_shell is None
    assert not inner.alive
    assert not _recovery_probes(inner)


@pytest.mark.asyncio
async def test_cmd_timeout_marks_broken_then_exit_recovers_without_quit():
    # No reply is scripted for the line, so the app never prompts again.
    session, inner = await _demo()
    with pytest.raises(AppShellTimeoutError):
        async with DemoShell.attach(session) as shell:
            await shell.cmd("SELECT 1")

    # The cmd line was written before the timeout; quit_cmd was NOT (shell broken).
    writes = _writes(inner)
    assert len(_launch_writes(writes)) == 1
    assert "SELECT 1\n" in writes
    assert "quit\n" not in writes
    # Broken exit interrupts the app, recovers the POSIX shell and releases the lock.
    interrupt_at = writes.index("\x03")
    assert any(_is_recovery_probe(w) for w in writes[interrupt_at + 1 :])
    assert inner.alive
    assert not inner._needs_recovery
    assert inner._app_shell is None


async def _two_exact_runs(session) -> None:
    assert (await session.run("echo one")).only.output == "bash:echo one"
    assert (await session.run("echo two")).only.output == "bash:echo two"


async def _refused(session) -> None:
    with pytest.raises(RuntimeError, match="not alive"):
        await session.run("echo x")


def _no_record_left(inner: DialectStreamSession) -> bool:
    return inner.markers.end_prefix not in inner._reader.unmatched


# --------------------------------------------------------------------------- #
# leaving the app — every exit confirms the shell, or leaves it flagged or dead
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
@pytest.mark.parametrize("end_with_probe", [False, True], ids=["end_first", "end_with_probe"])
async def test_a_clean_exit_reads_the_end_record_and_two_runs_are_exact(end_with_probe):
    session, inner = await _demo(end_with_probe=end_with_probe)
    async with DemoShell.attach(session):
        pass
    assert inner.alive
    assert not inner._needs_recovery
    assert inner._reader.unmatched == "\n"
    assert "\x03" not in _writes(inner)
    await _two_exact_runs(session)


@pytest.mark.asyncio
async def test_a_broken_exit_recovers_and_two_runs_are_exact():
    session, inner = await _demo()
    with pytest.raises(AppShellTimeoutError):
        async with DemoShell.attach(session) as shell:
            await shell.cmd("SELECT 1")
    assert "quit\n" not in _writes(inner)
    assert _no_record_left(inner)
    await _two_exact_runs(session)


@pytest.mark.asyncio
async def test_an_app_that_exited_on_its_own_leaves_two_exact_runs():
    session, inner = await _demo()
    async with DemoShell.attach(session):
        inner.feed(inner.shell.app_exits())
    assert _no_record_left(inner)
    await _two_exact_runs(session)


class _StayShell(DemoShell):
    quit_cmd = "stay"


@pytest.mark.asyncio
async def test_a_confirm_that_fails_leaves_the_session_dead_and_refused(monkeypatch):
    confirms_fail_fast(monkeypatch)
    session, inner = await _demo()
    async with _StayShell.attach(session):
        pass
    assert not inner.alive
    assert inner._app_shell is None
    await _refused(session)


@pytest.mark.asyncio
async def test_a_broken_exit_whose_app_survives_leaves_the_session_dead_and_refused(
    monkeypatch,
):
    confirms_fail_fast(monkeypatch)
    session, inner = await _demo(app_dies_on_interrupt=False)
    with pytest.raises(AppShellTimeoutError):
        async with DemoShell.attach(session) as shell:
            await shell.cmd("SELECT 1")
    assert not inner.alive
    await _refused(session)


@pytest.mark.asyncio
async def test_the_clean_exit_logs_its_quit_line():
    session, _inner, commands, _outputs = await app_session()
    async with DemoShell.attach(session):
        pass
    launched = commands.index(("mysql", LogMode.NORMAL))
    assert ("quit", LogMode.NORMAL) in commands[launched + 1 :]


@pytest.mark.asyncio
async def test_a_command_log_that_raises_on_the_quit_line_leaves_the_session_flagged():
    session, inner = await _demo()
    logged = session._log_command
    raising = [True]

    def log_command(text: str, mode: LogMode) -> None:
        if raising[0] and text == "quit":
            raise ValueError("sink failed")
        logged(text, mode)

    session._log_command = log_command
    with pytest.raises(ValueError, match="sink failed"):
        async with DemoShell.attach(session):
            pass
    assert "quit\n" not in _writes(inner)
    assert inner._needs_recovery
    assert inner._app_shell is None
    raising[0] = False
    await _two_exact_runs(session)


@pytest.mark.asyncio
async def test_under_a_dry_run_the_quit_is_announced_and_not_written():
    session, inner, commands, _outputs = await app_session()
    shell = DemoShell(session=session)
    await shell._enter()
    with active_context(dry_run=True):
        await shell._exit()
    assert ("[DRY RUN] send('quit\\n')", LogMode.NORMAL) in commands
    assert "quit\n" not in _writes(inner)
    assert inner._needs_recovery
    assert inner._app_shell is None


@pytest.mark.asyncio
async def test_the_clean_exit_refuses_a_dead_session():
    session, inner = await _demo()
    before: list[int] = []

    async def attach() -> None:
        async with DemoShell.attach(session):
            inner._alive = False
            before.append(len(_writes(inner)))

    with pytest.raises(RuntimeError, match="not alive"):
        await attach()
    assert [len(_writes(inner))] == before
    assert inner._app_shell is None


@pytest.mark.asyncio
async def test_a_quit_write_that_raises_leaves_the_session_flagged_and_the_error_surfaces():
    session, inner = await _demo()

    async def on_write(text: str) -> None:
        if text == "quit\n":
            raise OSError("write failed")

    with pytest.raises(OSError, match="write failed"):
        async with DemoShell.attach(session):
            inner.on_write = on_write
    assert inner._needs_recovery
    assert inner._app_shell is None
    inner.on_write = None
    await _two_exact_runs(session)


async def _cancel_exit_at(inner: DialectStreamSession, session, blocks) -> None:
    """Attach, then cancel the exit while the write *blocks* picks is held."""
    held = asyncio.Event()

    async def on_write(text: str) -> None:
        if blocks(text):
            held.set()
            await asyncio.Event().wait()

    async def attach() -> None:
        async with DemoShell.attach(session):
            inner.on_write = on_write

    task = asyncio.create_task(attach())
    await held.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert inner._needs_recovery
    assert inner._app_shell is None


@pytest.mark.asyncio
async def test_an_exit_cancelled_in_its_quit_write_leaves_the_session_flagged():
    session, inner = await _demo()
    await _cancel_exit_at(inner, session, lambda text: text == "quit\n")


@pytest.mark.asyncio
async def test_an_exit_cancelled_in_its_confirm_leaves_the_session_flagged():
    session, inner = await _demo()
    await _cancel_exit_at(inner, session, lambda text: probe_marker(text) is not None)


@pytest.mark.asyncio
async def test_a_broken_exit_cancelled_in_its_interrupt_leaves_the_session_flagged():
    session, inner = await _demo()
    held = asyncio.Event()

    async def on_write(text: str) -> None:
        if text == "\x03":
            held.set()
            await asyncio.Event().wait()

    async def attach() -> None:
        async with DemoShell.attach(session) as shell:
            inner.on_write = on_write
            await shell.cmd("SELECT 1")

    task = asyncio.create_task(attach())
    await held.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert inner._needs_recovery
    assert inner.alive
    assert inner._app_shell is None
    inner.on_write = None
    await _two_exact_runs(session)


# =========================================================================== #
# BaseHost.app_shell() — dedicated session lifecycle (Task 14)
# =========================================================================== #
#
# These tests drive a fake BaseHost whose `open_session` hands back a
# recording HostSession over the dialect fake, so `AppShell.attach`'s own
# launch/quit machinery runs for real while `switch_user`/`close` calls are
# captured for assertion.


class AppShellHost(BaseHost):
    """Minimal BaseHost whose open_session hands back a fixed recording session.

    NOT the ``RecordingHost`` of ``tests/unit/host/conftest.py`` — that one is
    the shared lifecycle double (products, dev tools, exec/put/get recording),
    and this one exists solely to hand ``AppShell.attach`` a scripted session.
    Named apart so a reader of either file knows which double is in play.
    """

    def __init__(self, session):
        self._session = session
        self.opened_names = []
        # Part of the BaseHost contract (close labels, power messages);
        # app_shell's session-close teardown_step names the host with it.
        self.name = "recording-host"

    @override
    async def open_session(self, name):
        self.opened_names.append(name)
        return self._session

    async def get(self, *a, **k):  # pragma: no cover — transfer is not under test
        raise NotImplementedError

    async def put(self, *a, **k):  # pragma: no cover — transfer is not under test
        raise NotImplementedError


async def _recording_demo(**shell_kw) -> tuple[AppShellHost, RecordingHostSession]:
    """Build an (AppShellHost, recording handle) pair over a mysql-like fake shell."""
    session, _inner = await _demo(**shell_kw)
    return AppShellHost(session), session


@pytest.mark.asyncio
async def test_app_shell_yields_attached_shell_on_fresh_session_and_closes():
    host, session = await _recording_demo()
    async with host.app_shell(DemoShell) as shell:
        assert isinstance(shell, DemoShell)
        # The shell is genuinely attached: the underlying lock names it.
        assert session._session._app_shell is shell

    # A single, collision-safe session name was opened for this shell class.
    assert len(host.opened_names) == 1
    name = host.opened_names[0]
    assert name.startswith("__appshell_demoshell_")
    assert name.endswith("__")
    # app_shell always closes the session it opened, on top of attach's own
    # quit/recover cleanup.
    assert ("close", None) in session.calls


@pytest.mark.asyncio
async def test_app_shell_switch_user_runs_before_launch():
    host, session = await _recording_demo()
    async with host.app_shell(DemoShell, user="mysql"):
        pass
    writes = session._shell.writes
    (launch_at,) = _launch_writes(writes)
    # Call ORDER matters: switch_user must land before the launch line is written.
    assert session.calls[0] == ("switch_user", "mysql", launch_at)
    assert "quit\n" in writes[launch_at:]
    assert session.calls[-1] == ("close", None)


@pytest.mark.asyncio
async def test_app_shell_uses_shell_cls_user_default_when_user_kwarg_omitted():
    class UserShell(DemoShell):
        user = "dbadmin"

    host, session = await _recording_demo()
    async with host.app_shell(UserShell):
        pass
    assert session.calls[0][:2] == ("switch_user", "dbadmin")


@pytest.mark.asyncio
async def test_app_shell_no_switch_user_when_target_is_none():
    host, session = await _recording_demo()
    async with host.app_shell(DemoShell):
        pass
    # DemoShell.user is None and no user= override was given: switch_user must
    # never be called; only the launch/quit writes (and the final close) happen.
    assert not [c for c in session.calls if c[0] == "switch_user"]
    writes = session._shell.writes
    (launch_at,) = _launch_writes(writes)
    assert launch_at < writes.index("quit\n")
    assert session.calls == [("close", None)]


@pytest.mark.asyncio
async def test_app_shell_closes_session_even_if_attach_raises():
    host, session = await _recording_demo(app_prompt="wrong> ")
    with pytest.raises(AppShellTimeoutError):
        async with host.app_shell(DemoShell):
            pytest.fail("body must not run when launch times out")
    assert ("close", None) in session.calls


# =========================================================================== #
# per-session timeout override — attach(timeout=)/app_shell(timeout=) (Task 18)
# =========================================================================== #
#
# Three-tier timeout model: cmd_timeout (ClassVar default) < attach/app_shell
# timeout= (per-session default) < cmd(timeout=) (per-command override, wins).
# These tests assert the actual timeout VALUE that reached ``expect``, not just
# that a call happened.


@pytest.mark.asyncio
async def test_attach_timeout_overrides_launch_expect():
    session, _inner = await _demo()
    async with DemoShell.attach(session, timeout=90.0):
        pass
    # The launch used the session override, not cmd_timeout.
    assert session.launches[0] == ("mysql", DemoShell.prompt, 90.0)


@pytest.mark.asyncio
async def test_attach_timeout_reported_in_launch_timeout_message():
    # A launch-prompt timeout under a session override must report the
    # session's timeout value in the error message, not the ClassVar default.
    session, _inner = await _demo(app_prompt="wrong> ")
    with pytest.raises(AppShellTimeoutError, match=r"within 90\.0s of launch"):
        async with DemoShell.attach(session, timeout=90.0):
            pytest.fail("body must not run when launch times out")


@pytest.mark.asyncio
async def test_host_app_shell_timeout_threads_through_to_attach():
    host, session = await _recording_demo()
    async with host.app_shell(DemoShell, timeout=45.0):
        pass
    assert session.launches[0] == ("mysql", DemoShell.prompt, 45.0)


@pytest.mark.asyncio
async def test_cmd_uses_session_timeout_but_per_command_wins():
    session, _inner = await _demo(app_replies={"SELECT 1\n": "1\n"})
    async with DemoShell.attach(session, timeout=50.0) as shell:
        await shell.cmd("SELECT 1")
        # No per-command timeout -> falls back to the session default (50.0).
        assert session.expected[-1] == (DemoShell.prompt, 50.0)
        await shell.cmd("SELECT 1", timeout=5.0)
        # Per-command timeout still wins over the session default.
        assert session.expected[-1] == (DemoShell.prompt, 5.0)


@pytest.mark.asyncio
async def test_cmd_default_unchanged_without_session_override():
    # Regression guard: with no session timeout and no per-command timeout,
    # the ClassVar cmd_timeout (30.0) still governs both launch and cmd.
    session, _inner = await _demo(app_replies={"SELECT 1\n": "1\n"})
    async with DemoShell.attach(session) as shell:
        await shell.cmd("SELECT 1")
    assert session.launches[0][2] == 30.0
    assert session.expected[0] == (DemoShell.prompt, 30.0)


# =========================================================================== #
# cmd_timeout tracks DEFAULT_COMMAND_TIMEOUT (Task 9)
# =========================================================================== #


def test_cmd_timeout_tracks_the_shared_constant():
    """AppShell must not carry a second copy of the default that can drift."""
    from otto.host.host import DEFAULT_COMMAND_TIMEOUT

    assert AppShell.cmd_timeout == DEFAULT_COMMAND_TIMEOUT


@pytest.mark.asyncio
async def test_per_session_override_is_not_clobbered_by_the_default():
    """The None sentinel must keep inheriting: a session override survives cmd()."""

    class _Shell(AppShell):
        launch = "python3"
        prompt = r">>> "

    session = MagicMock()
    session.send = AsyncMock()
    session.expect = AsyncMock(return_value=">>> ")
    session._unmapped = lambda text: text
    sh = _Shell(session=session, timeout=120.0)
    await sh.cmd("1+1")
    # cmd() passed no timeout, so it must use the session's 120.0 — not the class default.
    assert session.expect.await_args.kwargs["timeout"] == 120.0


# =========================================================================== #
# attach()'s exit teardown (G15 family — `_exit` is invisible to the rules)
# =========================================================================== #


@pytest.mark.asyncio
async def test_attach_body_error_is_not_masked_by_a_failing_exit(monkeypatch, caplog):
    """A dead-transport _exit must not replace the body's own exception.

    The dominant masking case: the caller's with-block raises because the app
    or transport wedged, and _exit's quit/recovery against that same dead
    transport raises too. Pre-fix, attach's bare `finally: await
    shell._exit()` reported the exit noise instead of the body's error.
    """

    async def dying_exit(self):
        raise ConnectionResetError("quit went to a dead transport")

    monkeypatch.setattr(DemoShell, "_exit", dying_exit)
    host, session = await _recording_demo()

    with (
        caplog.at_level("WARNING", logger="otto.host.connections"),
        pytest.raises(RuntimeError, match="app wedged"),
    ):
        async with host.app_shell(DemoShell):
            raise RuntimeError("app wedged")

    assert any("DemoShell: app-shell exit teardown failed" in r.message for r in caplog.records)
    assert ("close", None) in session.calls


@pytest.mark.asyncio
async def test_attach_clean_body_keeps_a_failing_exit_loud(monkeypatch):
    """On a clean body, a failed exit still raises — the session may be
    parked inside the REPL, and a caller-owned attach needs to hear that."""

    async def dying_exit(self):
        raise ConnectionResetError("quit went nowhere")

    monkeypatch.setattr(DemoShell, "_exit", dying_exit)
    host, session = await _recording_demo()

    with pytest.raises(ConnectionResetError, match="quit went nowhere"):
        async with host.app_shell(DemoShell):
            pass

    # app_shell's own wrapped teardown still closed the session behind it.
    assert ("close", None) in session.calls


# =========================================================================== #
# a launch that ends, or times out, before its prompt
# =========================================================================== #


@pytest.mark.asyncio
async def test_a_launch_that_ends_before_its_prompt_raises_what_it_printed_and_its_status():
    session, inner = await _demo(
        app_launch=None, replies={"mysql": ("bash: mysql: command not found", 127)}
    )
    with pytest.raises(AppShellLaunchError) as caught:
        async with DemoShell.attach(session):
            pytest.fail("the body must not run")
    error = caught.value
    assert str(error) == (
        "DemoShell: launch 'mysql' ended with status 127 before its prompt: "
        "bash: mysql: command not found"
    )
    assert (error.launch, error.retcode, error.output) == (
        "mysql",
        127,
        "bash: mysql: command not found",
    )
    assert not isinstance(error, TimeoutError)
    assert inner._app_shell is None
    assert inner.alive
    assert not inner._needs_recovery
    assert (await session.run("echo one")).only.output == "bash:echo one"
    assert (await session.run("echo two")).only.output == "bash:echo two"


@pytest.mark.asyncio
async def test_a_launch_that_ends_with_status_zero_is_a_launch_error_too():
    session, _inner = await _demo(app_launch=None, replies={"mysql": ("", 0)})
    with pytest.raises(AppShellLaunchError) as caught:
        async with DemoShell.attach(session):
            pytest.fail("the body must not run")
    assert str(caught.value) == "DemoShell: launch 'mysql' ended with status 0 before its prompt"


@pytest.mark.asyncio
async def test_the_launch_error_quotes_only_the_last_lines_and_carries_them_all():
    printed = "\n".join(f"l{i}" for i in range(1, 9))
    session, _inner = await _demo(app_launch=None, replies={"mysql": (printed, 1)})
    with pytest.raises(AppShellLaunchError) as caught:
        async with DemoShell.attach(session):
            pytest.fail("the body must not run")
    assert str(caught.value).endswith(": l4\nl5\nl6\nl7\nl8")
    assert caught.value.output == printed


@pytest.mark.asyncio
async def test_a_launch_timeout_shows_what_was_read():
    session, _inner = await _demo(app_banner="Welcome\n", app_prompt="wrong> ")
    with pytest.raises(AppShellTimeoutError) as caught:
        async with DemoShell.attach(session):
            pytest.fail("the body must not run")
    assert str(caught.value) == (
        f"DemoShell: prompt {DemoShell.prompt.pattern!r} not seen within 30.0s of launch "
        "'mysql'; last lines read:\nWelcome\nwrong> "
    )


@pytest.mark.asyncio
async def test_a_launch_timeout_on_a_frame_that_cannot_bracket_says_so():
    session, _inner = await _demo(command_frame=Unbracketed(), app_prompt="wrong> ")
    with pytest.raises(AppShellTimeoutError) as caught:
        async with DemoShell.attach(session):
            pytest.fail("the body must not run")
    assert str(caught.value).endswith(
        "; this session's command frame cannot tell a failed launch from a slow one"
        "; last lines read:\nwrong> "
    )


@pytest.mark.asyncio
async def test_a_launch_timeout_whose_app_survives_leaves_the_session_dead_and_refused(
    monkeypatch,
):
    confirms_fail_fast(monkeypatch)  # the stop's confirm must fail: the app survives
    session, inner = await _demo(app_dies_on_interrupt=False, app_prompt="wrong> ")
    with pytest.raises(AppShellTimeoutError):
        async with DemoShell.attach(session):
            pytest.fail("the body must not run")
    assert not inner.alive
    with pytest.raises(RuntimeError, match="not alive"):
        await session.run("echo x")


class _EarlyShell(AppShell):
    launch = "mysql"
    prompt = r"app> "


@pytest.mark.asyncio
async def test_what_arrived_with_the_first_prompt_reaches_the_first_cmd():
    session, inner = await _demo(app_greets=False, app_prompt="app> ", app_replies={"x\n": "out\n"})
    inner.feed(f"{inner.markers.begin}\r\napp> early\n")
    async with _EarlyShell.attach(session) as shell:
        assert (await shell.cmd("x")).output == "early\nout\n"


@pytest.mark.asyncio
async def test_a_log_callback_that_raises_on_the_started_launch_leaves_the_session_flagged():
    raising = [True]

    def output_log(text, _mode):
        if raising[0] and "mysql> " in text:
            raising[0] = False
            raise ValueError("log sink failed")

    session, inner, _commands, _outputs = await app_session()
    session._log_output = output_log
    with pytest.raises(ValueError, match="log sink failed"):
        async with DemoShell.attach(session):
            pytest.fail("the body must not run")
    assert inner._app_shell is None
    assert inner._needs_recovery
    assert (await session.run("echo one")).only.output == "bash:echo one"
    assert (await session.run("echo two")).only.output == "bash:echo two"


@pytest.mark.asyncio
async def test_a_launch_refused_before_typing_releases_the_lock():
    class Untypable(DemoShell):
        launch = "my\x03sql"

    session, inner = await _demo()
    with pytest.raises(UntypableCommandError):
        async with Untypable.attach(session):
            pytest.fail("the body must not run")
    assert inner._app_shell is None


@pytest.mark.asyncio
async def test_a_dry_run_launch_releases_the_lock():
    session, inner, commands, _outputs = await app_session()
    with active_context(dry_run=True), pytest.raises(CommandNotRunError):
        async with DemoShell.attach(session):
            pytest.fail("the body must not run")
    assert inner._app_shell is None
    assert "[DRY RUN] send('mysql\\n')" in [text for text, _mode in commands]
    assert not _launch_writes(_writes(inner))


# =========================================================================== #
# cmd() on an application that has exited
# =========================================================================== #


async def _exiting_demo(**shell_kw) -> tuple[RecordingHostSession, DialectStreamSession]:
    """A demo whose app answers ``SELECT 1`` and is ended by ``bye`` with status 3."""
    kw = {
        "app_replies": {"SELECT 1\n": "SELECT 1\n1\n", "bye\n": "closing\n"},
        "app_exits_on": {"bye\n": 3},
        **shell_kw,
    }
    return await _demo(**kw)


def _typed_nothing_at_exit(inner: DialectStreamSession, last_line: str) -> None:
    """The exit typed neither the quit line nor an interrupt: only recovery probes."""
    writes = _writes(inner)
    assert "quit\n" not in writes
    assert "\x03" not in writes
    after = writes[len(writes) - writes[::-1].index(last_line) :]
    assert after
    assert all(_is_recovery_probe(w) for w in after)


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [3, 0])
async def test_a_cmd_during_which_the_app_exits_raises_its_status_and_output(status):
    session, _inner = await _exiting_demo(app_exits_on={"bye\n": status})
    async with DemoShell.attach(session) as shell:
        with pytest.raises(AppShellExitedError) as caught:
            await shell.cmd("bye")
        error = caught.value
        assert str(error) == (
            f"DemoShell: the application had exited with status {status} "
            "when 'bye' was sent or answered: closing"
        )
        assert (error.command, error.retcode, error.output) == ("bye", status, "closing\n")
        assert not isinstance(error, TimeoutError)
        assert shell._broken is False
        with pytest.raises(AppShellExitedError):
            await shell.cmd("SELECT 1")


@pytest.mark.asyncio
async def test_the_output_of_an_echoed_coloured_farewell_is_reduced_once_and_parse_does_not_run(
    monkeypatch,
):
    def no_parse(*_args, **_kwargs):
        pytest.fail("parse must not run on an application that has exited")

    monkeypatch.setattr(app_shell_mod, "apply_parse", no_parse)
    session, _inner = await _exiting_demo(
        app_replies={"bye\n": "bye\r\n\x1b[32mGoodbye mysql> \x1b[m\r\n"}
    )
    async with DemoShell.attach(session) as shell:
        with pytest.raises(AppShellExitedError) as caught:
            await shell.cmd("bye", parse=int)
    assert caught.value.output == "Goodbye mysql> \n"


def test_the_reduction_cuts_the_prompt_before_it_drops_the_echo():
    class _Angle(AppShell):
        launch = "app"
        prompt = re.compile(r"\n> \Z")

    shell = _Angle(session=MagicMock())
    assert shell._strip_output("x", "x\n> ") == "x"
    assert shell._reduced("x", "x\n> ") == "> "


@pytest.mark.asyncio
async def test_app_written_crlf_under_onlcr_is_logged_once_and_reduced_once():
    session, inner, _commands, outputs = await app_session()
    async with DemoShell.attach(session) as shell:
        inner.feed("closing\r\r\n" + inner.shell.app_exits(3))
        with pytest.raises(AppShellExitedError) as caught:
            await shell.cmd("crash")
    assert caught.value.output == "closing\r\n"
    assert outputs.count(("closing\r", LogMode.NORMAL)) == 1


@pytest.mark.asyncio
async def test_an_end_record_already_unread_is_seen_by_the_first_cmd_and_the_exit_confirms():
    session, inner = await _exiting_demo()
    async with DemoShell.attach(session) as shell:
        inner.feed(inner.shell.app_exits(2))
        with pytest.raises(AppShellExitedError) as caught:
            await shell.cmd("SELECT 1")
    assert "SELECT 1\n" in _writes(inner)
    error = caught.value
    assert (error.command, error.retcode, error.output) == ("SELECT 1", 2, "")
    _typed_nothing_at_exit(inner, "SELECT 1\n")
    assert inner.alive
    assert not inner._needs_recovery
    await _two_exact_runs(session)


@pytest.mark.asyncio
async def test_a_stray_line_that_blocks_the_shell_leaves_the_session_dead_and_refused(
    monkeypatch,
):
    confirms_fail_fast(monkeypatch)
    session, inner = await _exiting_demo(stray_blocks=frozenset({"cat\n"}))
    async with DemoShell.attach(session) as shell:
        inner.feed(inner.shell.app_exits(2))
        with pytest.raises(AppShellExitedError):
            await shell.cmd("cat")
    assert not inner.alive
    await _refused(session)


class _UnanchoredShell(DemoShell):
    prompt = r"app> "


@pytest.mark.asyncio
async def test_an_unanchored_prompt_before_the_record_succeeds_and_the_next_cmd_raises():
    session, _inner = await _exiting_demo(
        app_prompt="app> ", app_replies={"bye\n": "app> "}, app_exits_on={"bye\n": 0}
    )
    async with _UnanchoredShell.attach(session) as shell:
        assert (await shell.cmd("bye")).status is Status.Success
        with pytest.raises(AppShellExitedError) as caught:
            await shell.cmd("x")
    assert caught.value.retcode == 0


@pytest.mark.asyncio
async def test_a_later_cmd_raises_a_new_error_and_types_nothing():
    session, inner = await _exiting_demo()
    async with DemoShell.attach(session) as shell:
        with pytest.raises(AppShellExitedError) as first:
            await shell.cmd("bye")
        before = list(_writes(inner))
        with pytest.raises(AppShellExitedError) as later:
            await shell.cmd("SELECT 1")
        assert _writes(inner) == before
    error = later.value
    assert str(error) == "DemoShell: the application has exited (status 3); 'SELECT 1' was not sent"
    assert (error.command, error.retcode, error.output) == ("SELECT 1", 3, "")
    assert error is not first.value


@pytest.mark.asyncio
async def test_the_exit_of_an_exited_shell_types_only_the_probe_and_two_runs_are_exact():
    session, inner = await _exiting_demo()
    async with DemoShell.attach(session) as shell:
        with pytest.raises(AppShellExitedError):
            await shell.cmd("bye")
    _typed_nothing_at_exit(inner, "bye\n")
    assert _no_record_left(inner)
    await _two_exact_runs(session)


@pytest.mark.asyncio
async def test_a_failure_in_that_exit_leaves_the_session_flagged_and_the_error_surfaces():
    session, inner = await _exiting_demo()

    async def on_write(text: str) -> None:
        if _is_recovery_probe(text):
            raise OSError("write failed")

    async def attach() -> None:
        async with DemoShell.attach(session) as shell:
            with pytest.raises(AppShellExitedError):
                await shell.cmd("bye")
            inner.on_write = on_write

    with pytest.raises(OSError, match="write failed"):
        await attach()
    assert inner._needs_recovery
    assert inner._app_shell is None


@pytest.mark.asyncio
async def test_a_cancellation_in_that_exit_leaves_the_session_flagged():
    session, inner = await _exiting_demo()
    held = asyncio.Event()

    async def on_write(text: str) -> None:
        if _is_recovery_probe(text):
            held.set()
            await asyncio.Event().wait()

    async def attach() -> None:
        async with DemoShell.attach(session) as shell:
            with pytest.raises(AppShellExitedError):
                await shell.cmd("bye")
            inner.on_write = on_write

    task = asyncio.create_task(attach())
    await held.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert inner._needs_recovery
    assert inner._app_shell is None


@pytest.mark.asyncio
async def test_a_log_callback_that_raises_on_the_end_text_still_records_the_exit():
    session, inner = await _exiting_demo()
    logged = session._log_output
    raising = [True]

    def output_log(text: str, mode: LogMode) -> None:
        if raising[0] and "closing" in text:
            raising[0] = False
            raise ValueError("log sink failed")
        logged(text, mode)

    session._log_output = output_log
    shells: list[DemoShell] = []

    async def attach() -> None:
        async with DemoShell.attach(session) as shell:
            shells.append(shell)
            await shell.cmd("bye")

    with pytest.raises(ValueError, match="log sink failed"):
        await attach()
    assert shells[0]._exited == 3
    _typed_nothing_at_exit(inner, "bye\n")
    await _two_exact_runs(session)


@pytest.mark.asyncio
async def test_a_literal_dollar_question_is_not_taken_for_the_record():
    session, inner = await _exiting_demo()
    literal = f"{inner.markers.end_prefix}$?__\n"
    inner.shell.app_replies["show\n"] = literal
    async with DemoShell.attach(session) as shell:
        result = await shell.cmd("show")
    assert result.status is Status.Success
    assert result.output == literal


@pytest.mark.asyncio
async def test_a_cmd_whose_prompt_comes_first_is_unchanged():
    session, _inner = await _exiting_demo()
    async with DemoShell.attach(session) as shell:
        assert (await shell.cmd("SELECT 1")).output == "1\n"
        assert session.expected[-1] == (DemoShell.prompt, 30.0)


@pytest.mark.asyncio
async def test_a_cmd_with_neither_prompt_nor_end_is_a_timeout_and_the_broken_exit():
    session, inner = await _exiting_demo()
    with pytest.raises(AppShellTimeoutError):
        async with DemoShell.attach(session) as shell:
            await shell.cmd("hang")
    assert "\x03" in _writes(inner)
    assert "quit\n" not in _writes(inner)


@pytest.mark.asyncio
async def test_on_a_frame_that_cannot_bracket_cmd_waits_for_the_prompt_alone():
    session, inner = await _exiting_demo(command_frame=Unbracketed())

    async def attach() -> None:
        async with DemoShell.attach(session) as shell:
            # An END record is waiting: a read that honoured it would raise
            # AppShellExitedError, not time out.
            inner.feed(end_record(inner.markers, 0) + "\r\n")
            await shell.cmd("bye")

    with pytest.raises(AppShellTimeoutError):
        await attach()


@pytest.mark.asyncio
async def test_bracketed_is_decided_at_enter_and_not_re_read():
    session, inner = await _exiting_demo(command_frame=Unbracketed())

    async def attach() -> None:
        async with DemoShell.attach(session) as shell:
            inner._frame = BashFrame()
            inner.feed(end_record(inner.markers, 0) + "\r\n")
            await shell.cmd("bye")

    with pytest.raises(AppShellTimeoutError):
        await attach()


class _GdbShell(AppShell):
    """A prompt whose pattern holds the carriage return the terminal puts before it."""

    launch = "gdb"
    prompt = re.compile(r"\r\n\(gdb\) \Z")
    quit_cmd = "quit"


@pytest.mark.asyncio
async def test_a_prompt_holding_a_carriage_return_is_cut_on_a_mapped_terminal():
    """The prompt and the echo are cut on the text as read, then the mapping is undone.

    The session's terminal mapping is measured (``onlcr``: a newline reads
    back as CR LF), not stubbed; a prompt written against the text as read
    must still be cut from the output.
    """
    shell = DialectShell(
        app_launch="gdb\n",
        app_prompt="\r\n(gdb) ",
        app_quit="quit\n",
        app_replies={"info\n": "info\r\none\r\ntwo"},
    )
    session, _inner, _commands, _outputs = await app_session(shell)
    async with _GdbShell.attach(session) as gdb:
        result = await gdb.cmd("info")
    assert result.output == "one\ntwo"
