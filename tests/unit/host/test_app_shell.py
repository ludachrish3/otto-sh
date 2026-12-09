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
import pytest_asyncio
from pydantic import SecretStr, ValidationError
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
from otto.host.host import BaseHost, CredentialExpect
from otto.host.session import AppReply, HostSession
from otto.logger.mode import LogMode, resolve_mode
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


@pytest.mark.parametrize("pattern", [r"\n> \Z", "line\n> ", r"\r\n\(gdb\) \Z", r"[\r\n]> "])
def test_a_prompt_with_a_line_break_is_refused_where_the_class_is_defined(pattern):
    with pytest.raises(TypeError, match="holds a line break") as refused:

        class Broken(AppShell):
            launch = "app"
            prompt = pattern

    assert f"Broken.prompt {pattern!r}" in str(refused.value)
    assert "r'> \\Z'" in str(refused.value)


@pytest.mark.parametrize(
    "pattern", [r">>> \Z", r"[^\n]*> \Z", r"\\n> ", r"(?m)^> \Z", r"\x0a> ", r"\s> "]
)
def test_a_prompt_without_a_detected_line_break_is_accepted(pattern):
    class Accepted(AppShell):
        launch = "app"
        prompt = pattern

    assert Accepted.prompt.pattern == pattern


@pytest.mark.parametrize("name", ["sentinel", "newline", "expect_0", "expect_12"])
def test_a_prompt_group_named_like_otto_s_is_refused_where_the_class_is_defined(name):
    pattern = rf"(?P<{name}>app)> \Z"
    refusal = rf"defines the group '{name}'.*rename the group"
    with pytest.raises(TypeError, match=refusal) as refused:

        class Taken(AppShell):
            launch = "app"
            prompt = pattern

    assert f"Taken.prompt {pattern!r}" in str(refused.value)


# --------------------------------------------------------------------------- #
# entry — launch, yield instance, quit + recover + unlock on exit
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
    async with DemoShell(session):
        pass
    writes = _writes(inner)
    assert len(_launch_writes(writes)) == int(restated)
    assert ("mysql\n" in writes) is not restated


@pytest.mark.asyncio
async def test_attach_launches_yields_and_cleans_up():
    session, inner = await _demo()
    async with DemoShell(session) as shell:
        assert isinstance(shell, DemoShell)
        # The lock is held: the underlying session names this shell.
        assert inner._app_shell is shell

    # Launch framed, then quit, and nothing after it: the leave read the
    # application's END record instead of probing the shell.
    writes = _writes(inner)
    frame = BashFrame().frame("mysql", m=inner.markers)
    launch_at, quit_at = writes.index(frame), writes.index("quit\n")
    assert launch_at < quit_at
    assert writes.count(frame) == writes.count("quit\n") == 1
    assert len(_launch_writes(writes)) == 1
    assert writes[quit_at + 1 :] == []
    assert shell.exit_status == 0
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
    async with DemoShell(session):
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
    async with DemoShell(session) as first:
        with pytest.raises(AppShellActiveError, match="DemoShell"):
            async with DemoShell(session):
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
    async with DemoShell(session) as shell:
        result = await shell.cmd("SELECT 1")

    assert isinstance(result, ShellResult)
    assert result.status is Status.Success
    assert result.command == "SELECT 1"
    # Echoed "SELECT 1" line and trailing "mysql> " prompt removed.
    assert result.output == "1"


@pytest.mark.asyncio
async def test_cmd_handles_echo_off_apps():
    # No echoed command line — only the output and the prompt.
    session, _inner = await _demo(app_replies={"SELECT 42\n": "42\n"})
    async with DemoShell(session) as shell:
        result = await shell.cmd("SELECT 42")
    assert result.output == "42"


@pytest.mark.asyncio
async def test_cmd_keeps_ansi_sequences():
    # The command output contract: what the program printed, escape
    # sequences included, less one trailing line end.
    session, _inner = await _demo(app_replies={"SELECT 1\n": "SELECT 1\n\x1b[32mgreen\x1b[0m\n"})
    async with DemoShell(session) as shell:
        result = await shell.cmd("SELECT 1")
    assert result.output == "\x1b[32mgreen\x1b[0m"


@pytest.mark.asyncio
async def test_a_parse_sees_the_contract_output():
    # A pattern anchored at the end of the text matches: the line end the
    # reply ended in is not part of what parse= receives.
    class AtEnd(Parsed):
        pattern = re.compile(r"(?P<key>\w+)=(?P<n>\d+)\Z")
        key: str
        n: int

    session, _inner = await _demo(app_replies={"SELECT 1\n": "SELECT 1\na=5\n"})
    async with DemoShell(session) as shell:
        result = await shell.cmd("SELECT 1", parse=AtEnd)
    assert result.status is Status.Success
    assert (result.parsed.key, result.parsed.n) == ("a", 5)
    assert result.output == "a=5"


@pytest.mark.asyncio
async def test_cmd_with_parse_returns_typed_value():
    session, _inner = await _demo(app_replies={"SELECT 1\n": "SELECT 1\na=5\n"})
    async with DemoShell(session) as shell:
        result = await shell.cmd("SELECT 1", parse=Kv)
    assert result.status is Status.Success
    assert isinstance(result.parsed, Kv)
    assert (result.parsed.key, result.parsed.n) == ("a", 5)
    assert result.output == "a=5"


@pytest.mark.asyncio
async def test_cmd_parse_mismatch_is_failed_result_not_exception():
    session, _inner = await _demo(app_replies={"SELECT 1\n": "SELECT 1\nnope\n"})
    async with DemoShell(session) as shell:
        result = await shell.cmd("SELECT 1", parse=Kv)
    # A parse mismatch is a DATA problem: failed ShellResult, not a raise.
    assert result.status is Status.Failed
    assert result.parsed is None
    assert result.msg  # names what didn't match
    # Output is preserved for debugging.
    assert result.output == "nope"


@pytest.mark.asyncio
async def test_cmd_type_conversion_failure_is_failed_result_not_exception():
    # Spec §10 contract: the regex MATCHES ("n=abc") but pydantic can't convert
    # "abc" to int. Because it's a DATA problem, cmd(parse=Model) must return a
    # failed ShellResult end-to-end (output preserved) rather than letting a
    # pydantic ValidationError escape.
    session, _inner = await _demo(app_replies={"SELECT 1\n": "SELECT 1\nn=abc\n"})
    async with DemoShell(session) as shell:
        result = await shell.cmd("SELECT 1", parse=IntN)
    assert result.status is Status.Failed
    assert result.parsed is None
    assert result.msg  # names the model that matched but failed validation
    assert "IntN" in result.msg
    # Output is preserved for debugging even though validation failed.
    assert result.output == "n=abc"


# --------------------------------------------------------------------------- #
# failure semantics — prompt timeout raises; state handled on unwind
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_launch_timeout_stops_the_session_at_once_and_unlocks():
    # The launch prompt never arrives -> AppShellTimeoutError from _enter,
    # the launch step having already interrupted the app and recovered.
    session, inner = await _demo(app_prompt="wrong> ")
    with pytest.raises(AppShellTimeoutError):
        async with DemoShell(session):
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
        async with DemoShell(session, timeout=60.0):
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
        async with DemoShell(session, timeout=60.0):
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
        async with DemoShell(session):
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
        async with DemoShell(session) as shell:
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
async def test_a_clean_exit_reads_the_end_record_and_two_runs_are_exact():
    session, inner = await _demo()
    async with DemoShell(session) as shell:
        pass
    assert inner.alive
    assert not inner._needs_recovery
    assert inner._reader.unmatched == "\n"
    assert "\x03" not in _writes(inner)
    assert shell.exit_status == 0
    await _two_exact_runs(session)


@pytest.mark.asyncio
async def test_an_end_record_that_comes_only_with_a_probe_is_not_waited_for_past_the_leave():
    # The record is held until a probe is written: the leave's read of it
    # times out, and the leave interrupts the application and confirms the
    # shell, whose probe reply carries the record.
    session, inner = await _demo(end_with_probe=True)
    async with DemoShell(session) as shell:
        pass
    assert inner.alive
    assert not inner._needs_recovery
    assert inner._reader.unmatched == "\n"
    assert "\x03" in _writes(inner)
    assert shell.exit_status is None
    await _two_exact_runs(session)


@pytest.mark.asyncio
async def test_a_broken_exit_recovers_and_two_runs_are_exact():
    session, inner = await _demo()
    with pytest.raises(AppShellTimeoutError):
        async with DemoShell(session) as shell:
            await shell.cmd("SELECT 1")
    assert "quit\n" not in _writes(inner)
    assert _no_record_left(inner)
    await _two_exact_runs(session)


@pytest.mark.asyncio
async def test_an_app_that_exited_on_its_own_leaves_two_exact_runs():
    session, inner = await _demo()
    async with DemoShell(session):
        inner.feed(inner.shell.app_exits())
    assert _no_record_left(inner)
    await _two_exact_runs(session)


class _StayShell(DemoShell):
    quit_cmd = "stay"


@pytest.mark.asyncio
async def test_a_confirm_that_fails_leaves_the_session_dead_and_refused(monkeypatch):
    confirms_fail_fast(monkeypatch)
    # The application ignores the quit line and survives the interrupt that follows.
    session, inner = await _demo(app_dies_on_interrupt=False)
    async with _StayShell(session):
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
        async with DemoShell(session) as shell:
            await shell.cmd("SELECT 1")
    assert not inner.alive
    await _refused(session)


@pytest.mark.asyncio
async def test_the_clean_exit_logs_its_quit_line():
    session, _inner, commands, _outputs = await app_session()
    async with DemoShell(session):
        pass
    launched = commands.index(("mysql", LogMode.QUIET))
    assert ("quit", LogMode.QUIET) in commands[launched + 1 :]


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
        async with DemoShell(session):
            pass
    assert "quit\n" not in _writes(inner)
    assert inner._needs_recovery
    assert inner._app_shell is None
    raising[0] = False
    await _two_exact_runs(session)


@pytest.mark.asyncio
async def test_under_a_dry_run_the_quit_is_announced_and_not_written():
    session, inner, commands, _outputs = await app_session()
    shell = DemoShell(session)
    shell._take_lock(session)
    await shell._start(session, shell._launch_line(session))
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
        async with DemoShell(session):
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
        async with DemoShell(session):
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
        async with DemoShell(session):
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
async def _silent_leave(session, inner: DialectStreamSession) -> asyncio.Task:
    """Leave a ``_StayShell`` whose application never answers: every read of the leave waits."""

    async def attach() -> None:
        async with _StayShell(session):
            inner.block_when_silent = True

    return asyncio.create_task(attach())


@pytest.mark.asyncio
async def test_an_exit_cancelled_while_it_waits_for_the_end_leaves_the_session_flagged():
    session, inner = await _demo()
    task = await _silent_leave(session, inner)
    # The first read that waits is the look at what is pending; the cancel
    # lands in the wait that follows the quit line.
    while "stay\n" not in _writes(inner):
        await inner.blocked.wait()
        inner.blocked.clear()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert _writes(inner).count("stay\n") == 1
    assert inner._needs_recovery
    assert inner._app_shell is None


@pytest.mark.asyncio
async def test_an_exit_cancelled_while_it_looks_at_what_is_pending_types_nothing_and_is_flagged():
    session, inner = await _demo()
    task = await _silent_leave(session, inner)
    await inner.blocked.wait()
    assert "stay\n" not in _writes(inner)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert "stay\n" not in _writes(inner)
    assert inner._needs_recovery
    assert inner._app_shell is None


@pytest.mark.asyncio
async def test_a_broken_exit_cancelled_in_its_interrupt_leaves_the_session_flagged():
    session, inner = await _demo()
    held = asyncio.Event()

    async def on_write(text: str) -> None:
        if text == "\x03":
            held.set()
            await asyncio.Event().wait()

    async def attach() -> None:
        async with DemoShell(session) as shell:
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
# an AppShell constructed on a host — dedicated session lifecycle
# =========================================================================== #
#
# These tests drive a fake BaseHost whose `open_session` hands back a
# recording HostSession over the dialect fake, so `AppShell`'s own
# launch/quit machinery runs for real while `switch_user`/`close` calls are
# captured for assertion.


class AppShellHost(BaseHost):
    """Minimal BaseHost whose open_session hands back a fixed recording session.

    NOT the ``RecordingHost`` of ``tests/unit/host/conftest.py`` — that one is
    the shared lifecycle double (products, dev tools, exec/put/get recording),
    and this one exists solely to hand ``AppShell`` a scripted session.
    Named apart so a reader of either file knows which double is in play.
    """

    def __init__(self, session):
        self._session = session
        self.opened_names = []
        # Part of the BaseHost contract (close labels, power messages);
        # the host target's session-close teardown_step names the host with it.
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
async def test_a_host_target_switches_user_before_launch():
    host, session = await _recording_demo()
    async with DemoShell(host, user="mysql"):
        pass
    writes = session._shell.writes
    (launch_at,) = _launch_writes(writes)
    # Call ORDER matters: switch_user must land before the launch line is written.
    assert session.calls[0] == ("switch_user", "mysql", launch_at)
    assert "quit\n" in writes[launch_at:]
    assert session.calls[-1] == ("close", None)


@pytest.mark.asyncio
async def test_a_host_target_types_no_switch_user_when_no_user_is_named():
    host, session = await _recording_demo()
    async with DemoShell(host):
        pass
    # DemoShell.user is None and no user= override was given: switch_user must
    # never be called; only the launch/quit writes (and the final close) happen.
    assert not [c for c in session.calls if c[0] == "switch_user"]
    writes = session._shell.writes
    (launch_at,) = _launch_writes(writes)
    assert launch_at < writes.index("quit\n")
    assert session.calls == [("close", None)]


@pytest.mark.asyncio
async def test_a_host_target_closes_its_session_when_the_launch_times_out():
    host, session = await _recording_demo(app_prompt="wrong> ")
    with pytest.raises(AppShellTimeoutError):
        async with DemoShell(host):
            pytest.fail("body must not run when launch times out")
    assert ("close", None) in session.calls


# =========================================================================== #
# per-shell timeout override — the constructor's timeout=
# =========================================================================== #
#
# Three-tier timeout model: cmd_timeout (ClassVar default) < the constructor's
# timeout= (per-shell default) < cmd(timeout=) (per-command override, wins).
# These tests assert the actual timeout VALUE that reached ``expect``, not just
# that a call happened.


@pytest.mark.asyncio
async def test_attach_timeout_overrides_launch_expect():
    session, _inner = await _demo()
    async with DemoShell(session, timeout=90.0):
        pass
    # The launch used the session override, not cmd_timeout.
    assert session.launches[0] == ("mysql", DemoShell.prompt, 90.0)


@pytest.mark.asyncio
async def test_attach_timeout_reported_in_launch_timeout_message():
    # A launch-prompt timeout under a session override must report the
    # session's timeout value in the error message, not the ClassVar default.
    session, _inner = await _demo(app_prompt="wrong> ")
    with pytest.raises(AppShellTimeoutError, match=r"within 90\.0s of launch"):
        async with DemoShell(session, timeout=90.0):
            pytest.fail("body must not run when launch times out")


@pytest.mark.asyncio
async def test_a_host_target_threads_its_timeout_through_to_the_launch():
    host, session = await _recording_demo()
    async with DemoShell(host, timeout=45.0):
        pass
    assert session.launches[0] == ("mysql", DemoShell.prompt, 45.0)


@pytest.mark.asyncio
async def test_cmd_uses_session_timeout_but_per_command_wins():
    session, _inner = await _demo(app_replies={"SELECT 1\n": "1\n"})
    async with DemoShell(session, timeout=50.0) as shell:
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
    async with DemoShell(session) as shell:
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

    session = MagicMock(spec=HostSession)
    # An instance attribute, which a spec of the class cannot see.
    session._session = MagicMock()
    session._app_cmd = AsyncMock(return_value=AppReply(text="", status=None))
    session._app_output = lambda text, *, line_ending: text
    sh = _Shell(session, timeout=120.0)
    # cmd() runs only for the application that holds the session.
    session._session._app_shell = sh
    await sh.cmd("1+1")
    # cmd() passed no timeout, so it must use the session's 120.0 — not the class default.
    assert session._app_cmd.await_args.kwargs["timeout"] == 120.0


# =========================================================================== #
# the exit teardown (G15 family — `_exit` is invisible to the rules)
# =========================================================================== #


@pytest.mark.asyncio
async def test_attach_body_error_is_not_masked_by_a_failing_exit(monkeypatch, caplog):
    """A dead-transport _exit must not replace the body's own exception.

    The dominant masking case: the caller's with-block raises because the app
    or transport wedged, and _exit's quit/recovery against that same dead
    transport raises too. A bare `finally: await shell._exit()` would report
    the exit noise instead of the body's error.
    """

    async def dying_exit(self):
        raise ConnectionResetError("quit went to a dead transport")

    monkeypatch.setattr(DemoShell, "_exit", dying_exit)
    host, session = await _recording_demo()

    with (
        caplog.at_level("WARNING", logger="otto.host.connections"),
        pytest.raises(RuntimeError, match="app wedged"),
    ):
        async with DemoShell(host):
            raise RuntimeError("app wedged")

    assert any("DemoShell: app-shell exit teardown failed" in r.message for r in caplog.records)
    assert ("close", None) in session.calls


@pytest.mark.asyncio
async def test_attach_clean_body_keeps_a_failing_exit_loud(monkeypatch):
    """On a clean body, a failed exit still raises — the session may be
    parked inside the REPL, and a caller that passed its own session needs to
    hear that."""

    async def dying_exit(self):
        raise ConnectionResetError("quit went nowhere")

    monkeypatch.setattr(DemoShell, "_exit", dying_exit)
    host, session = await _recording_demo()

    with pytest.raises(ConnectionResetError, match="quit went nowhere"):
        async with DemoShell(host):
            pass

    # The host target's own teardown still closed the session behind it.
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
        async with DemoShell(session):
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
        async with DemoShell(session):
            pytest.fail("the body must not run")
    assert str(caught.value) == "DemoShell: launch 'mysql' ended with status 0 before its prompt"


@pytest.mark.asyncio
async def test_the_launch_error_quotes_only_the_last_lines_and_carries_them_all():
    printed = "\n".join(f"l{i}" for i in range(1, 9))
    session, _inner = await _demo(app_launch=None, replies={"mysql": (printed, 1)})
    with pytest.raises(AppShellLaunchError) as caught:
        async with DemoShell(session):
            pytest.fail("the body must not run")
    assert str(caught.value).endswith(": l4\nl5\nl6\nl7\nl8")
    assert caught.value.output == printed


@pytest.mark.asyncio
async def test_a_launch_timeout_shows_what_was_read():
    session, _inner = await _demo(app_banner="Welcome\n", app_prompt="wrong> ")
    with pytest.raises(AppShellTimeoutError) as caught:
        async with DemoShell(session):
            pytest.fail("the body must not run")
    assert str(caught.value) == (
        f"DemoShell: prompt {DemoShell.prompt.pattern!r} not seen within 30.0s of launch "
        "'mysql'; last lines read:\nWelcome\nwrong> "
    )


@pytest.mark.asyncio
async def test_a_launch_timeout_on_a_frame_that_cannot_bracket_says_so():
    session, _inner = await _demo(command_frame=Unbracketed(), app_prompt="wrong> ")
    with pytest.raises(AppShellTimeoutError) as caught:
        async with DemoShell(session):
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
        async with DemoShell(session):
            pytest.fail("the body must not run")
    assert not inner.alive
    with pytest.raises(RuntimeError, match="not alive"):
        await session.run("echo x")


class _EarlyShell(AppShell):
    launch = "mysql"
    prompt = r"app> "
    quit_cmd = "quit"


@pytest.mark.asyncio
async def test_what_arrived_with_the_first_prompt_reaches_the_first_cmd():
    session, inner = await _demo(app_greets=False, app_prompt="app> ", app_replies={"x\n": "out\n"})
    inner.feed(f"{inner.markers.begin}\r\napp> early\n")
    async with _EarlyShell(session) as shell:
        assert (await shell.cmd("x")).output == "early\nout"


@pytest.mark.asyncio
async def test_a_log_callback_that_raises_on_the_started_launch_leaves_the_session_flagged():
    raising = [True]

    def output_log(text, _mode):
        if raising[0] and "Welcome" in text:
            raising[0] = False
            raise ValueError("log sink failed")

    session, inner, _commands, _outputs = await app_session(
        DialectShell(
            app_launch="mysql\n",
            app_prompt="mysql> ",
            app_quit="quit\n",
            app_banner="Welcome\n",
            app_dies_on_interrupt=True,
        )
    )
    session._log_output = output_log
    with pytest.raises(ValueError, match="log sink failed"):
        async with DemoShell(session):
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
        async with Untypable(session):
            pytest.fail("the body must not run")
    assert inner._app_shell is None


@pytest.mark.asyncio
async def test_a_dry_run_launch_releases_the_lock():
    session, inner, commands, _outputs = await app_session()
    with active_context(dry_run=True), pytest.raises(CommandNotRunError):
        async with DemoShell(session):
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
    """The exit typed nothing at all: *last_line*, the application's, is the last write."""
    writes = _writes(inner)
    assert "quit\n" not in writes
    assert "\x03" not in writes
    assert writes[-1] == last_line


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [3, 0])
async def test_a_cmd_during_which_the_app_exits_raises_its_status_and_output(status):
    session, _inner = await _exiting_demo(app_exits_on={"bye\n": status})
    async with DemoShell(session) as shell:
        with pytest.raises(AppShellExitedError) as caught:
            await shell.cmd("bye")
        error = caught.value
        assert str(error) == (
            f"DemoShell: the application had exited with status {status} "
            "when 'bye' was sent or answered: closing"
        )
        assert (error.command, error.retcode, error.output) == ("bye", status, "closing")
        assert not isinstance(error, TimeoutError)
        assert shell._broken is False
        with pytest.raises(AppShellExitedError):
            await shell.cmd("SELECT 1")


@pytest.mark.asyncio
async def test_the_output_of_an_echoed_coloured_farewell_is_unmapped_once_and_parse_does_not_run(
    monkeypatch,
):
    def no_parse(*_args, **_kwargs):
        pytest.fail("parse must not run on an application that has exited")

    monkeypatch.setattr(app_shell_mod, "apply_parse", no_parse)
    session, _inner = await _exiting_demo(
        app_replies={"bye\n": "bye\r\n\x1b[32mGoodbye mysql> \x1b[m\r\n"}
    )
    async with DemoShell(session) as shell:
        with pytest.raises(AppShellExitedError) as caught:
            await shell.cmd("bye", parse=int)
    assert caught.value.output == "\x1b[32mGoodbye mysql> \x1b[m"


@pytest.mark.asyncio
async def test_app_written_crlf_under_onlcr_is_logged_once_and_reduced_once():
    session, inner, _commands, outputs = await app_session()
    async with DemoShell(session) as shell:
        inner.feed("closing\r\r\n" + inner.shell.app_exits(3))
        with pytest.raises(AppShellExitedError) as caught:
            await shell.cmd("crash")
    assert caught.value.output == "closing\r"
    assert outputs.count(("closing\r", LogMode.QUIET)) == 1


@pytest.mark.asyncio
async def test_an_end_record_already_unread_is_seen_by_the_first_cmd_and_the_exit_types_nothing():
    session, inner = await _exiting_demo()
    async with DemoShell(session) as shell:
        inner.feed(inner.shell.app_exits(2))
        with pytest.raises(AppShellExitedError) as caught:
            await shell.cmd("SELECT 1")
    # The record had arrived: the line is not typed, and neither is the quit.
    assert "SELECT 1\n" not in _writes(inner)
    error = caught.value
    assert (error.command, error.retcode, error.output) == ("SELECT 1", 2, "")
    (launch_at,) = _launch_writes(_writes(inner))
    _typed_nothing_at_exit(inner, _writes(inner)[launch_at])
    assert inner.alive
    assert not inner._needs_recovery
    await _two_exact_runs(session)


@pytest.mark.asyncio
async def test_a_line_that_would_block_the_shell_is_not_typed_once_the_end_has_arrived():
    # Before the pending END record was looked at, "cat" reached the shell,
    # blocked it, and the session was found dead; now it is never typed.
    session, inner = await _exiting_demo(stray_blocks=frozenset({"cat\n"}))
    async with DemoShell(session) as shell:
        inner.feed(inner.shell.app_exits(2))
        with pytest.raises(AppShellExitedError) as caught:
            await shell.cmd("cat")
    assert caught.value.retcode == 2
    assert "cat\n" not in _writes(inner)
    assert inner.alive
    await _two_exact_runs(session)


class _UnanchoredShell(DemoShell):
    prompt = r"app> "


@pytest.mark.asyncio
async def test_an_unanchored_prompt_before_the_record_succeeds_and_the_next_cmd_raises():
    session, _inner = await _exiting_demo(
        app_prompt="app> ", app_replies={"bye\n": "app> "}, app_exits_on={"bye\n": 0}
    )
    async with _UnanchoredShell(session) as shell:
        assert (await shell.cmd("bye")).status is Status.Success
        with pytest.raises(AppShellExitedError) as caught:
            await shell.cmd("x")
    assert caught.value.retcode == 0


@pytest.mark.asyncio
async def test_a_later_cmd_raises_a_new_error_and_types_nothing():
    session, inner = await _exiting_demo()
    async with DemoShell(session) as shell:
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
async def test_the_exit_of_an_exited_shell_types_nothing_and_two_runs_are_exact():
    session, inner = await _exiting_demo()
    async with DemoShell(session) as shell:
        with pytest.raises(AppShellExitedError):
            await shell.cmd("bye")
    _typed_nothing_at_exit(inner, "bye\n")
    assert _no_record_left(inner)
    await _two_exact_runs(session)


@pytest.mark.asyncio
async def test_a_literal_dollar_question_is_not_taken_for_the_record():
    session, inner = await _exiting_demo()
    literal = f"{inner.markers.end_prefix}$?__\n"
    inner.shell.app_replies["show\n"] = literal
    async with DemoShell(session) as shell:
        result = await shell.cmd("show")
    assert result.status is Status.Success
    assert result.output == f"{inner.markers.end_prefix}$?__"


@pytest.mark.asyncio
async def test_a_cmd_whose_prompt_comes_first_is_unchanged():
    session, _inner = await _exiting_demo()
    async with DemoShell(session) as shell:
        assert (await shell.cmd("SELECT 1")).output == "1"
        assert session.expected[-1] == (DemoShell.prompt, 30.0)


@pytest.mark.asyncio
async def test_a_cmd_with_neither_prompt_nor_end_is_a_timeout_and_the_broken_exit():
    session, inner = await _exiting_demo()
    with pytest.raises(AppShellTimeoutError):
        async with DemoShell(session) as shell:
            await shell.cmd("hang")
    assert "\x03" in _writes(inner)
    assert "quit\n" not in _writes(inner)


@pytest.mark.asyncio
async def test_on_a_frame_that_cannot_bracket_cmd_waits_for_the_prompt_alone():
    session, inner = await _exiting_demo(command_frame=Unbracketed())

    async def attach() -> None:
        async with DemoShell(session) as shell:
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
        async with DemoShell(session) as shell:
            inner._frame = BashFrame()
            inner.feed(end_record(inner.markers, 0) + "\r\n")
            await shell.cmd("bye")

    with pytest.raises(AppShellTimeoutError):
        await attach()


# =========================================================================== #
# cmd() on the read engine: the line once, output live, no echo, no prompt
# =========================================================================== #


async def _app(**session_kw):
    """A mysql-like app's handle over a stream session: (session, inner, commands, outputs)."""
    shell = DialectShell(
        app_launch="mysql\n", app_prompt="mysql> ", app_quit="quit\n", app_dies_on_interrupt=True
    )
    return await app_session(shell, **session_kw)


@pytest_asyncio.fixture
async def demo():
    """A DemoShell's session on a terminal."""
    return await _app()


@pytest_asyncio.fixture
async def demo_pipe():
    """A DemoShell's session on a pipe: the session reads no terminal."""
    return await _app(terminal=False)


@pytest_asyncio.fixture
async def demo_bare():
    """A DemoShell's session whose frame cannot bracket a launch: no END record can end a read."""
    return await _app(command_frame=Unbracketed())


def _texts(outputs: list[tuple[str, LogMode]]) -> list[str]:
    return [text for text, _mode in outputs]


async def _replied(demo, reply: str, text: str = "show"):
    """Run ``cmd(text)`` against *reply*; return the result and the lines it logged."""
    session, inner, _commands, outputs = demo
    inner.shell.app_replies[text + "\n"] = reply
    async with DemoShell(session) as shell:
        before = len(outputs)
        result = await shell.cmd(text)
        logged = _texts(outputs[before:])
    return result, logged


@pytest.mark.asyncio
async def test_cmd_logs_its_line_once_as_a_command_line(demo):
    session, inner, commands, outputs = demo
    inner.shell.app_replies["show\n"] = "show\nrow\n"
    async with DemoShell(session) as shell:
        before = len(commands)
        await shell.cmd("show")
        assert commands[before:] == [("show", LogMode.QUIET)]
    assert "show" not in _texts(outputs)


@pytest.mark.asyncio
async def test_cmd_logs_each_output_line_as_it_arrives(demo, monkeypatch):
    session, inner, _commands, outputs = demo
    inner.shell.app_replies["show\n"] = "a\nb\n"
    async with DemoShell(session) as shell:
        before = len(outputs)
        seen: list[list[str]] = []
        reads = inner.read_transport_match

        async def read_transport_match(*, pattern):
            seen.append(_texts(outputs[before:]))
            return await reads(pattern=pattern)

        monkeypatch.setattr(inner, "read_transport_match", read_transport_match)
        await shell.cmd("show")
    # Each line is logged before the next read begins.
    assert seen[:3] == [[], ["a"], ["a", "b"]]


@pytest.mark.asyncio
async def test_cmd_logs_neither_the_echo_nor_the_prompt(demo):
    result, logged = await _replied(demo, "show\na\nb\n")
    assert logged == ["a", "b"]
    assert result.output == "a\nb"


@pytest.mark.asyncio
async def test_a_first_line_equal_to_the_text_is_output_on_a_pipe(demo_pipe):
    assert not demo_pipe[1].reads_a_terminal
    result, logged = await _replied(demo_pipe, "show\nrest\n")
    assert result.output == "show\nrest"
    assert logged == ["show", "rest"]


@pytest.mark.asyncio
async def test_a_first_line_equal_to_the_text_is_the_echo_on_a_terminal(demo):
    result, logged = await _replied(demo, "show\nrest\n")
    assert result.output == "rest"
    assert logged == ["rest"]


@pytest.mark.asyncio
async def test_an_echo_wrapped_in_ansi_sequences_is_still_the_echo(demo):
    result, logged = await _replied(demo, "\x1b[1mshow\x1b[0m\r\nrest\n")
    assert result.output == "rest"
    assert logged == ["rest"]


@pytest.mark.asyncio
async def test_a_blank_line_after_the_echo_is_the_first_output_line(demo):
    result, logged = await _replied(demo, "show\n\nrest\n")
    assert result.output == "\nrest"
    assert logged == ["", "rest"]


@pytest.mark.asyncio
async def test_cmd_output_on_a_mapped_terminal_has_its_line_ends_undone(demo):
    result, logged = await _replied(demo, "show\r\na\r\nb\r\n")
    assert result.output == "a\nb"
    assert logged == ["a", "b"]


@pytest.mark.asyncio
async def test_a_cmd_timeout_logs_the_complete_lines_and_writes_no_interrupt(demo):
    session, inner, _commands, outputs = demo
    async with DemoShell(session) as shell:
        before = len(outputs)
        inner.feed("a\nhalf")
        with pytest.raises(AppShellTimeoutError):
            await shell.cmd("show")
        assert _texts(outputs[before:]) == ["a"]
        assert "\x03" not in _writes(inner)
        assert not inner._needs_recovery
        assert shell._broken
    # The leave interrupted the application and confirmed the shell.
    writes = _writes(inner)
    assert "quit\n" not in writes
    assert any(_is_recovery_probe(w) for w in writes[writes.index("\x03") + 1 :])
    assert inner.alive
    assert not inner._needs_recovery


async def _cancelled_cmd(inner: DialectStreamSession, shell: DemoShell) -> None:
    """Cancel ``cmd("show")`` while its read waits for the application."""
    inner.block_when_silent = True
    task = asyncio.create_task(shell.cmd("show"))
    # The first read that waits is the look at what is pending; the cancel
    # lands in the read that follows the line.
    while "show\n" not in _writes(inner):
        await inner.blocked.wait()
        inner.blocked.clear()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    inner.block_when_silent = False


@pytest.mark.asyncio
async def test_a_cancelled_cmd_marks_the_shell_broken_and_the_leave_interrupts(demo):
    session, inner, _commands, _outputs = demo
    async with DemoShell(session) as shell:
        await _cancelled_cmd(inner, shell)
        assert shell._broken
        assert inner._needs_recovery
        assert "\x03" not in _writes(inner)
    writes = _writes(inner)
    interrupt_at = writes.index("\x03")
    assert writes.index("show\n") < interrupt_at
    assert "quit\n" not in writes
    assert any(_is_recovery_probe(w) for w in writes[interrupt_at + 1 :])
    assert inner.alive
    assert not inner._needs_recovery
    await _two_exact_runs(session)


def _raising_on(session, line: str) -> None:
    """Make *session*'s output log raise on *line*."""
    logged = session._log_output

    def output_log(text: str, mode: LogMode) -> None:
        if text == line:
            raise ValueError("log sink failed")
        logged(text, mode)

    session._log_output = output_log


async def _own_status(session) -> None:
    """A run after the shell reads its own status, never an application's END record."""
    result = (await session.run("true")).only
    assert (result.output, result.retcode) == ("bash:true", 0)


@pytest.mark.asyncio
async def test_a_sink_that_raises_before_the_end_record_leaves_no_record_for_the_next_command():
    session, inner = await _exiting_demo()
    shells: list[DemoShell] = []

    async def attach() -> None:
        async with DemoShell(session) as shell:
            shells.append(shell)
            _raising_on(session, "closing")
            await shell.cmd("bye")

    with pytest.raises(ValueError, match="log sink failed"):
        await attach()
    assert shells[0]._broken
    assert shells[0]._exited is None
    writes = _writes(inner)
    assert "\x03" in writes[writes.index("bye\n") :]
    assert "quit\n" not in writes
    assert _no_record_left(inner)
    await _own_status(session)


@pytest.mark.asyncio
async def test_a_sink_that_raises_on_the_final_text_finds_the_exit_recorded():
    session, inner = await _exiting_demo(app_replies={"bye\n": "closing"})
    shells: list[DemoShell] = []

    async def attach() -> None:
        async with DemoShell(session) as shell:
            shells.append(shell)
            _raising_on(session, "closing")
            await shell.cmd("bye")

    with pytest.raises(ValueError, match="log sink failed"):
        await attach()
    assert shells[0]._exited == 3
    _typed_nothing_at_exit(inner, "bye\n")
    await _two_exact_runs(session)


@pytest.mark.asyncio
async def test_the_write_counts_against_the_timeout(demo):
    session, inner, _commands, _outputs = demo

    async def on_write(text: str) -> None:
        if text == "show\n":
            await asyncio.Event().wait()

    async with DemoShell(session) as shell:
        inner.on_write = on_write
        # Bounded, so a write the timeout does not cover fails the test
        # instead of hanging it: a plain TimeoutError is no AppShellTimeoutError.
        with pytest.raises(AppShellTimeoutError, match=r"within 0\.05s"):
            await asyncio.wait_for(shell.cmd("show", timeout=0.05), 10.0)
        inner.on_write = None
        assert shell._broken


@pytest.mark.asyncio
async def test_an_application_killed_by_a_signal_mid_cmd_is_reported_exited_and_the_leave_types_nothing():  # noqa: E501 — the name is the case
    session, inner = await _exiting_demo(app_replies={}, app_exits_on={"crunch\n": 137})
    async with DemoShell(session) as shell:
        with pytest.raises(AppShellExitedError) as caught:
            await shell.cmd("crunch")
        assert shell._broken is False
    assert (caught.value.retcode, caught.value.output) == (137, "")
    _typed_nothing_at_exit(inner, "crunch\n")
    await _own_status(session)


@pytest.mark.asyncio
async def test_an_application_that_exits_on_its_own_error_mid_cmd_is_reported_exited():
    shell_kw = {
        "app_launch": "mysql\n",
        "app_prompt": "mysql> ",
        "app_quit": "quit\n",
        "app_replies": {"bad\n": "ERROR 1064: syntax\n"},
        "app_exits_on": {"bad\n": 2},
    }
    session, inner, _commands, outputs = await app_session(DialectShell(**shell_kw))
    async with DemoShell(session) as shell:
        with pytest.raises(AppShellExitedError) as caught:
            await shell.cmd("bad")
        before = list(_writes(inner))
        with pytest.raises(AppShellExitedError):
            await shell.cmd("SELECT 1")
        assert _writes(inner) == before
    assert (caught.value.retcode, caught.value.output) == (2, "ERROR 1064: syntax")
    assert _texts(outputs).count("ERROR 1064: syntax") == 1


@pytest.mark.asyncio
async def test_an_unbracketed_application_that_ended_times_out_and_the_interrupt_leave_confirms_the_shell(  # noqa: E501 — the name is the case
    demo_bare,
):
    session, inner, _commands, _outputs = demo_bare
    async with DemoShell(session) as shell:
        # A bare launch owes no END record: nothing can say the application ended.
        owed = inner.shell.app_exits(0)
        assert owed == ""
        with pytest.raises(AppShellTimeoutError):
            await shell.cmd("show")
        assert shell._broken
    writes = _writes(inner)
    interrupt_at = writes.index("\x03")
    assert writes.index("show\n") < interrupt_at
    assert "quit\n" not in writes
    assert any(_is_recovery_probe(w) for w in writes[interrupt_at + 1 :])
    assert inner.alive
    assert not inner._needs_recovery
    await _two_exact_runs(session)


@pytest.mark.asyncio
async def test_any_other_exception_out_of_the_read_marks_the_shell_broken(demo, monkeypatch):
    session, inner, _commands, _outputs = demo
    inner.shell.app_replies["show\n"] = "x\n"
    async with DemoShell(session) as shell:
        reads = inner.read_transport_match
        armed = [True]

        async def read_transport_match(*, pattern):
            if armed[0]:
                armed[0] = False
                # Not a lost transport: _connection_lost_errors does not name it.
                raise RuntimeError("reader failed")
            return await reads(pattern=pattern)

        monkeypatch.setattr(inner, "read_transport_match", read_transport_match)
        with pytest.raises(RuntimeError, match="reader failed"):
            await shell.cmd("show")
        assert shell._broken
        assert not inner._needs_recovery
        assert inner.alive
    writes = _writes(inner)
    assert "\x03" in writes[writes.index("show\n") :]
    assert "quit\n" not in writes
    assert inner.alive
    assert not inner._needs_recovery


@pytest.mark.asyncio
async def test_a_cancelled_cmd_whose_application_had_already_ended_leaves_no_end_record_unread(
    demo,
):
    session, inner, _commands, _outputs = demo
    async with DemoShell(session) as shell:
        await _cancelled_cmd(inner, shell)
        # The application ends after the cancel: its END record is still unread.
        inner.feed(inner.shell.app_exits(5))
        assert shell._broken
    writes = _writes(inner)
    assert "\x03" in writes[writes.index("show\n") :]
    assert "quit\n" not in writes
    assert inner.alive
    assert not inner._needs_recovery
    assert _no_record_left(inner)
    await _own_status(session)


@pytest.mark.asyncio
async def test_a_lost_transport_in_cmd_marks_the_session_dead_and_raises(demo):
    session, inner, _commands, _outputs = demo

    async def attach() -> None:
        async with DemoShell(session) as shell:
            inner.lose_transport()
            await shell.cmd("show")

    with pytest.raises(asyncio.IncompleteReadError):
        await attach()
    assert not inner.alive
    # Nothing was typed after the line: not the interrupt, not a probe, not the quit line.
    assert _writes(inner)[-1] == "show\n"
    assert inner._app_shell is None


class _Abort(BaseException):
    """Neither an Exception nor a cancellation: what a KeyboardInterrupt is to the handlers.

    A real KeyboardInterrupt raised in a task escapes the event loop, so the
    test raises its own kind of the same class shape.
    """


@pytest.mark.asyncio
async def test_a_line_whose_read_pattern_is_refused_types_nothing_and_leaves_the_shell_usable(demo):
    session, inner, _commands, _outputs = demo
    inner.shell.app_replies["show\n"] = "row\n"
    async with DemoShell(session) as shell:
        before = list(_writes(inner))
        # A prompt group named as one of otto's parts is refused at the
        # pattern's build, before anything is written.
        shell.prompt = re.compile(r"(?P<sentinel>mysql)> \Z")
        with pytest.raises(ValueError, match="sentinel"):
            await shell.cmd("show")
        del shell.prompt
        assert _writes(inner) == before
        assert not inner._needs_recovery
        assert not shell._broken
        assert (await shell.cmd("show")).output == "row"
    assert "quit\n" in _writes(inner)


@pytest.mark.asyncio
async def test_a_base_exception_from_the_read_after_the_write_breaks_the_shell(demo, monkeypatch):
    session, inner, _commands, _outputs = demo
    inner.shell.app_replies["show\n"] = "x\n"
    async with DemoShell(session) as shell:
        reads = inner.read_transport_match
        armed = [True]

        async def read_transport_match(*, pattern):
            if armed[0]:
                armed[0] = False
                raise _Abort
            return await reads(pattern=pattern)

        monkeypatch.setattr(inner, "read_transport_match", read_transport_match)
        with pytest.raises(_Abort):
            await shell.cmd("show")
        assert shell._broken
        assert not inner._needs_recovery
    writes = _writes(inner)
    assert "\x03" in writes[writes.index("show\n") :]
    assert "quit\n" not in writes
    assert inner.alive


@pytest.mark.asyncio
async def test_a_cmd_cancelled_during_its_write_breaks_the_shell(demo):
    session, inner, _commands, _outputs = demo
    writing = asyncio.Event()

    async def on_write(text: str) -> None:
        if text == "show\n":
            writing.set()
            await asyncio.Event().wait()

    async with DemoShell(session) as shell:
        inner.on_write = on_write
        task = asyncio.create_task(shell.cmd("show"))
        await writing.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        inner.on_write = None
        assert shell._broken
        assert inner._needs_recovery
    writes = _writes(inner)
    assert "\x03" in writes
    assert "quit\n" not in writes
    assert inner.alive


async def _timed_out_cmd(session, inner: DialectStreamSession, shell: DemoShell) -> None:
    """``cmd("show")`` times out: the application prints nothing for it."""
    with pytest.raises(AppShellTimeoutError):
        await shell.cmd("show")


async def _sink_raised_cmd(session, inner: DialectStreamSession, shell: DemoShell) -> None:
    """``cmd("show")``'s log callback raises on its first output line; the rest stays unread."""
    inner.shell.app_replies["show\n"] = "show\nboom\nrest\n"
    logged = session._log_output
    _raising_on(session, "boom")
    with pytest.raises(ValueError, match="log sink failed"):
        await shell.cmd("show")
    session._log_output = logged


async def _reader_failed_cmd(session, inner: DialectStreamSession, shell: DemoShell) -> None:
    """``cmd("show")``'s first read after the write raises an error that is no lost transport."""
    reads = inner.read_transport_match
    armed = [True]

    async def read_transport_match(*, pattern):
        if armed[0]:
            armed[0] = False
            raise RuntimeError("reader failed")
        return await reads(pattern=pattern)

    inner.read_transport_match = read_transport_match  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="reader failed"):
        await shell.cmd("show")
    del inner.read_transport_match


_FAILED_CMDS = {
    "timeout": (_timed_out_cmd, "ok"),
    # The earlier reply's unread tail is what the next line's read finds first.
    "log callback raised": (_sink_raised_cmd, "rest"),
    "reader failed": (_reader_failed_cmd, "ok"),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", list(_FAILED_CMDS))
async def test_a_cmd_after_a_failed_one_is_typed_as_it_is_and_only_the_leave_interrupts(
    demo, failure
):
    session, inner, _commands, _outputs = demo
    fail, output = _FAILED_CMDS[failure]
    inner.shell.app_replies["again\n"] = "again\nok\n"
    async with DemoShell(session) as shell:
        await fail(session, inner, shell)
        assert shell._broken
        assert not inner._needs_recovery
        mark = len(_writes(inner))
        result = await shell.cmd("again")
        # Only its own line: no interrupt, no recovery probe in between.
        assert _writes(inner)[mark:] == ["again\n"]
        assert result.output == output
    writes = _writes(inner)
    interrupt_at = writes.index("\x03")
    assert interrupt_at > mark
    assert "quit\n" not in writes
    assert any(_is_recovery_probe(w) for w in writes[interrupt_at + 1 :])
    assert inner.alive


@pytest.mark.asyncio
async def test_a_cmd_after_a_cancelled_one_recovers_the_session_first(demo):
    session, inner, _commands, _outputs = demo
    inner.shell.app_replies["again\n"] = "again\nok\n"
    async with DemoShell(session) as shell:
        await _cancelled_cmd(inner, shell)
        assert shell._broken
        assert inner._needs_recovery
        mark = len(_writes(inner))
        # The recovery interrupts the application before anything else is
        # typed; this fake application dies on it, so the line reaches bash.
        with pytest.raises(AppShellTimeoutError):
            await shell.cmd("again")
        assert _writes(inner)[mark] == "\x03"
        assert any(_is_recovery_probe(w) for w in _writes(inner)[mark + 1 :])
    writes = _writes(inner)
    assert "\x03" in writes[writes.index("again\n") :]
    assert "quit\n" not in writes


@pytest.mark.asyncio
async def test_a_send_after_a_caught_timeout_types_no_interrupt(demo):
    session, inner, _commands, _outputs = demo
    async with DemoShell(session) as shell:
        await _timed_out_cmd(session, inner, shell)
        mark = len(_writes(inner))
        await session.send("raw\n")
        assert _writes(inner)[mark:] == ["raw\n"]
    writes = _writes(inner)
    assert "\x03" in writes[mark:]
    assert "quit\n" not in writes
    assert inner.alive


def _unread_once(monkeypatch, inner: DialectStreamSession, text: str) -> None:
    """Make the next take of *inner*'s unread text return *text*."""
    queued = [text]
    take = inner._take_unread

    async def take_unread() -> str:
        return queued.pop() if queued else await take()

    monkeypatch.setattr(inner, "_take_unread", take_unread)


@pytest.mark.asyncio
async def test_a_bracketed_cmd_timeout_whose_take_holds_the_end_record_reports_the_exit(
    demo, monkeypatch
):
    session, inner, _commands, outputs = demo
    async with DemoShell(session) as shell:
        record = end_record(inner.markers, 4)
        # The look before the line consumes nothing: the one take is the timeout's.
        _unread_once(monkeypatch, inner, f"a\n{record}\nb\n")
        before = len(outputs)
        with pytest.raises(AppShellExitedError) as caught:
            await shell.cmd("show")
        # Nothing from the record on is logged.
        assert _texts(outputs[before:]) == ["a"]
    assert (caught.value.retcode, caught.value.output) == (4, "a")


@pytest.mark.asyncio
async def test_an_unbracketed_cmd_timeout_cuts_nothing_from_what_was_unread(demo_bare, monkeypatch):
    session, inner, _commands, outputs = demo_bare
    async with DemoShell(session) as shell:
        record = end_record(inner.markers, 4)
        _unread_once(monkeypatch, inner, f"a\n{record}\nb\n")
        before = len(outputs)
        with pytest.raises(AppShellTimeoutError):
            await shell.cmd("show")
        assert _texts(outputs[before:]) == ["a", record, "b"]


# =========================================================================== #
# cmd(): expects= and log=, as run takes them
# =========================================================================== #


def _asking(inner: DialectStreamSession) -> None:
    """The app asks ``Drop table? [y/N] `` (no line end) of ``drop``, and answers ``y``."""
    reply = inner.shell._app_reply
    inner.shell._app_reply = lambda text: (  # type: ignore[method-assign]
        "drop\nDrop table? [y/N] " if text == "drop\n" else reply(text)
    )
    inner.shell.app_replies["y\n"] = "dropped\n"


@pytest.mark.asyncio
async def test_cmd_answers_a_question_the_application_asks(demo):
    session, inner, _commands, _outputs = demo
    _asking(inner)
    async with DemoShell(session) as shell:
        result = await shell.cmd("drop", expects=(r"\[y/N\] ", "y\n"))
    assert _writes(inner).count("y\n") == 1
    assert result.status is Status.Success
    # The reply continued past the question to the prompt.
    assert result.output == "Drop table? [y/N] dropped"


@pytest.mark.asyncio
async def test_the_question_is_logged_inside_its_line_as_run_logs_it(demo):
    session, inner, _commands, outputs = demo
    _asking(inner)
    async with DemoShell(session) as shell:
        before = len(outputs)
        await shell.cmd("drop", expects=[(r"\[y/N\] ", "y\n")])
    assert _texts(outputs[before:]) == ["Drop table? [y/N] dropped"]


@pytest.mark.asyncio
async def test_a_credential_expect_is_refused_before_anything_is_typed(demo):
    session, inner, _commands, _outputs = demo
    inner.shell.app_replies["show\n"] = "show\nrow\n"
    async with DemoShell(session) as shell:
        typed = len(_writes(inner))
        with pytest.raises(TypeError, match="expects"):
            await shell.cmd(
                "show", expects=CredentialExpect(r"Password:", SecretStr("x"), "u", "h")
            )
        assert len(_writes(inner)) == typed
        assert not inner._needs_recovery
        assert shell._broken is False
        assert (await shell.cmd("show")).output == "row"


@pytest.mark.asyncio
async def test_log_quiet_keeps_cmd_off_the_console_and_in_the_verbose_log(demo):
    session, inner, commands, outputs = demo
    inner.shell.app_replies["show\n"] = "show\nrow\n"
    async with DemoShell(session) as shell:
        before_commands, before_outputs = len(commands), len(outputs)
        await shell.cmd("show", log=LogMode.QUIET)
        assert commands[before_commands:] == [("show", LogMode.QUIET)]
        assert outputs[before_outputs:] == [("row", LogMode.QUIET)]


@pytest.mark.asyncio
async def test_log_never_logs_nothing_for_this_call_only(demo):
    session, inner, commands, outputs = demo
    inner.shell.app_replies["show\n"] = "show\nrow\n"
    async with DemoShell(session) as shell:
        before_commands, before_outputs = len(commands), len(outputs)
        result = await shell.cmd("show", log=LogMode.NEVER)
        assert (commands[before_commands:], outputs[before_outputs:]) == ([], [])
        assert result.output == "row"
        await shell.cmd("show")
        assert commands[before_commands:] == [("show", LogMode.QUIET)]
        assert outputs[before_outputs:] == [("row", LogMode.QUIET)]


@pytest.mark.asyncio
async def test_a_host_s_standing_never_is_not_lifted_by_a_call_s_normal():
    session, inner, commands, outputs = await _app(
        fold_log=lambda mode: resolve_mode(LogMode.NEVER, mode, default=LogMode.QUIET)
    )
    inner.shell.app_replies["show\n"] = "show\nrow\n"
    async with DemoShell(session) as shell:
        before_commands, before_outputs = len(commands), len(outputs)
        result = await shell.cmd("show", log=LogMode.NORMAL)
        assert result.output == "row"
        assert (commands[before_commands:], outputs[before_outputs:]) == ([], [])
