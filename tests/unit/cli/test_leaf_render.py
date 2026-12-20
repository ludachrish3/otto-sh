"""The leaf-invoke render seam: return values become output + exit codes.

Pins the documented "Return values" contract (``docs/extend/extending-cli-reference.md``)
at the wrapper: a registered command or instruction returns an ``otto.result``
family value and the process exit code derives from its own ``exit_code``; a
plain non-``None`` value is printed as-is with exit 0; ``None`` renders
NOTHING unless the leaf installs a :class:`~otto.cli.invoke.RenderPolicy`
(``ctx.meta``) opting into a completion message — every side-effect-only
first-party leaf returns ``None``, so a default "done" line here would leak
into every otto command.

Wrapper-level tests drive the PRODUCTION seam through
``tests/_fixtures/dispatch.DispatchRunner`` (``resolve_spec_command`` +
``wrap_leaf_callbacks``, exactly what the root dispatch composes) — the
cleanest driver for exit-code assertions, since click's standalone main
converts the render's ``typer.Exit`` into the process exit code. The direct
``render_leaf_value`` tests below cover the branch matrix (migrated from the
retired ``expose._render_result`` unit tests).
"""

import dataclasses
import warnings
from pathlib import Path

import pytest
import typer
from typing_extensions import override

from otto.cli.invoke import RENDER_POLICY_KEY, RenderPolicy, render_leaf_value
from otto.result import CliReport, CommandResult, NotRunResult, Result, Results, ShellResult
from otto.utils import Status
from tests._fixtures.dispatch import DispatchRunner
from tests.unit.host.test_parsing import Row

# ---------------------------------------------------------------------------
# The production seam: return values rendered by the leaf-invoke wrapper
# ---------------------------------------------------------------------------


def test_async_leaf_failing_result_exits_nonzero_with_message():
    """A failing Result from a plain async leaf → red msg + its exit code."""
    app = typer.Typer(name="fail-tool")

    @app.command()
    async def flaky() -> Result:
        return Result(status=Status.Failed, msg="did not converge")

    r = DispatchRunner().invoke(app, [])
    assert r.exit_code == 1, r.output
    assert "did not converge" in r.output


def test_results_retcode_passes_through_as_exit_code():
    """A Results carrying a shell retcode surfaces it ssh-like, unchanged."""
    app = typer.Typer(name="retcode-tool")

    @app.command()
    async def run42() -> Results:
        return Results.collect(
            items=[CommandResult(status=Status.Failed, output="", command="exit 42", retcode=42)]
        )

    r = DispatchRunner().invoke(app, [])
    assert r.exit_code == 42, r.output


def test_never_ran_command_result_exits_255():
    """retcode -1 (command never ran) maps to ssh's connection-error 255."""
    app = typer.Typer(name="noran-tool")

    @app.command()
    async def broken() -> CommandResult:
        return CommandResult(status=Status.Error, command="x", retcode=-1)

    r = DispatchRunner().invoke(app, [])
    assert r.exit_code == 255, r.output


def test_plain_value_is_printed_with_exit_zero():
    """The documented third-party fallback: non-Result values print as-is."""
    app = typer.Typer(name="facts-tool")

    @app.command()
    async def facts() -> list:
        return ["third", "party"]

    r = DispatchRunner().invoke(app, [])
    assert r.exit_code == 0, r.output
    assert "third" in r.output


def test_bare_string_list_still_prints_as_one_pretty_object():
    """A plain ``list[str]`` still renders as one pretty object, unlike a list with a renderable.

    Pins the pre-image (commit 1a84b2ee) output for a leaf like ``otto host
    <id> ls``/``glob`` (``src/otto/host/file_ops.py``): a list with no Rich
    renderable goes through the single ``rprint()`` fallback below, not one
    line per string. Companion to
    :func:`test_rich_renderables_in_a_verb_list_render_as_themselves`, which
    pins the OTHER branch — this one must go red if the renderable-aware
    branch is ever widened back to firing on every list.
    """
    app = typer.Typer(name="files-tool")

    @app.command()
    async def files() -> list:
        return ["a.txt", "b.txt"]

    r = DispatchRunner().invoke(app, [])
    assert r.exit_code == 0, r.output
    assert r.output == "['a.txt', 'b.txt']\n"


def test_rich_renderables_in_a_verb_list_render_as_themselves():
    """A Table and a Text interleaved with strings print in order, brackets intact.

    Spec: 2026-09-14 probe survey, §9. Companion to
    :func:`test_bare_string_list_still_prints_as_one_pretty_object`: this
    list carries a renderable, so it takes the per-item branch instead.
    """
    from rich import box
    from rich.table import Table
    from rich.text import Text

    app = typer.Typer(name="table-tool")

    @app.command()
    async def rows() -> list:
        t = Table(box=box.ROUNDED)
        t.add_column("protocol")
        t.add_row(Text("ssh"))
        return ["before", t, Text("login 'admin [ssh]'"), "after"]

    r = DispatchRunner().invoke(app, [])
    assert r.exit_code == 0, r.output
    before, protocol, brackets, after = (
        r.output.index("before"),
        r.output.index("protocol"),
        r.output.index("[ssh]"),
        r.output.index("after"),
    )
    assert before < protocol < brackets < after
    assert "╭" in r.output


def test_none_return_is_silent_by_default():
    """Every first-party leaf returns None — the seam MUST NOT print for it.

    Exact-stdout assertion: a spurious "done" line here would appear on every
    otto command (the hazard the None-silent default exists to prevent).
    """
    app = typer.Typer(name="quiet-tool")

    @app.command()
    async def quiet() -> None:
        pass

    r = DispatchRunner().invoke(app, [])
    assert r.exit_code == 0, r.output
    assert r.output == ""


def test_none_message_policy_opts_into_a_completion_line():
    """A leaf that wants a completion message says so via RenderPolicy."""
    app = typer.Typer(name="verb-tool")

    @app.command()
    async def verb(ctx: typer.Context) -> None:
        ctx.meta[RENDER_POLICY_KEY] = RenderPolicy(none_message="done")

    r = DispatchRunner().invoke(app, [])
    assert r.exit_code == 0, r.output
    assert "done" in r.output


def test_otto_test_exit_code_reaches_the_process_silently(otto_test_cli, monkeypatch):
    """`otto test NAME`'s rc reaches the process without a printed line.

    Two halves of that contract: pytest's own rc survives verbatim — NOT
    flattened to 1 — and nothing is printed, because pytest already reported
    everything the user needs.
    """
    from otto.suite.run import SuiteRunResult

    def fake_run_tests(names, **kw):
        return SuiteRunResult(
            exit_code=5,
            junit_paths=[],
            stability_report=None,
            stability_unstable=False,
            output_dir=Path(),
        )

    monkeypatch.setattr("otto.suite.run.run_tests", fake_run_tests)
    r = otto_test_cli(["test", "test_x"])

    assert r.exit_code == 5, r.output
    assert r.output == ""


def test_success_message_policy_renders_on_ok_result():
    """RenderPolicy.success replaces value-rendering for an ok, non-command Result."""
    app = typer.Typer(name="xfer-tool")

    @app.command()
    async def xfer(ctx: typer.Context) -> Result:
        ctx.meta[RENDER_POLICY_KEY] = RenderPolicy(success="Transfer complete.")
        return Result(status=Status.Success)

    r = DispatchRunner().invoke(app, [])
    assert r.exit_code == 0, r.output
    assert "Transfer complete." in r.output


def test_sync_leaf_return_value_shares_the_render_path():
    """Sync and async leaves render through the same seam (one path after the bridge)."""
    app = typer.Typer(name="sync-tool")

    @app.command()
    def status() -> Result:
        return Result(status=Status.Error, msg="backend down")

    r = DispatchRunner().invoke(app, [])
    assert r.exit_code == 2, r.output
    assert "backend down" in r.output


def test_unstable_renders_its_report_then_exits_3():
    """``Status.Unstable`` is a full answer that found something wrong: print it all, exit 3.

    The value renders exactly as an ok one would (no red message in its
    place), and only then does the exit code say what was found.
    """
    app = typer.Typer(name="unstable-tool")

    @app.command()
    async def survey() -> Result:
        return Result(status=Status.Unstable, value=["first line", "second line"])

    r = DispatchRunner().invoke(app, [])
    assert r.exit_code == 3, r.output
    assert "first line" in r.output
    assert "second line" in r.output


def test_unstable_with_only_a_message_prints_it_then_exits_3():
    """No value to print: the message is what was found, so it is printed, never swallowed."""
    app = typer.Typer(name="unstable-tool")

    @app.command()
    async def survey() -> Result:
        return Result(status=Status.Unstable, msg="the lab data disagrees with the device")

    r = DispatchRunner().invoke(app, [])
    assert r.exit_code == 3, r.output
    assert "the lab data disagrees with the device" in r.output


# ---------------------------------------------------------------------------
# render_leaf_value branch matrix (direct calls)
# ---------------------------------------------------------------------------


def _exit_code(value, policy=None):
    try:
        render_leaf_value(value, policy)
    except typer.Exit as e:
        return e.exit_code
    return 0


def test_command_retcode_passthrough():
    res = Results.collect(
        items=[CommandResult(status=Status.Failed, output="", command="exit 42", retcode=42)]
    )
    assert _exit_code(res) == 42


def test_command_never_ran_exits_255():
    assert _exit_code(CommandResult(status=Status.Error, command="x", retcode=-1)) == 255


def test_status_mapping_for_plain_results():
    assert _exit_code(Result(status=Status.Error, msg="boom")) == 2
    assert _exit_code(Result(status=Status.Failed, msg="no")) == 1
    assert _exit_code(Result(status=Status.Skipped)) == 0


def test_ok_result_prints_success_message(capsys):
    render_leaf_value(Result(status=Status.Success), RenderPolicy(success="Transfer complete."))
    assert "Transfer complete." in capsys.readouterr().out


def test_ok_transfer_mapping_prints_per_file_lines(capsys):
    per_file = {Path("a.bin"): Result(status=Status.Success, value=Path("/dst/a.bin"))}
    render_leaf_value(Result(status=Status.Success, value=per_file))
    out = capsys.readouterr().out
    assert "a.bin" in out
    assert "/dst/a.bin" in out


def test_failed_mapping_prints_per_entry_diagnostics(capsys):
    per_file = {Path("b.bin"): Result(status=Status.Error, msg="b.bin: reset")}
    with pytest.raises(typer.Exit) as excinfo:
        render_leaf_value(Result(status=Status.Error, value=per_file, msg="1 file failed"))
    assert excinfo.value.exit_code == 2  # plain Result: exit_code == status.value (Error)
    assert "b.bin: reset" in capsys.readouterr().out


def test_a_failed_transfer_prints_each_files_error_once(capsys):
    """#1219: the aggregate's msg joins the entries' messages, so printing both said it twice."""
    from otto.host.transfer.base import aggregate_transfer

    per_file = {
        Path("a.bin"): Result(status=Status.Error, msg="a.bin: moving failed: Connection lost"),
        Path("b.bin"): Result(status=Status.Error, msg="b.bin: checksum mismatch"),
        Path("c.bin"): Result(status=Status.Success, value=Path("/dst/c.bin")),
    }
    with pytest.raises(typer.Exit) as excinfo:
        render_leaf_value(aggregate_transfer(per_file=per_file))
    assert excinfo.value.exit_code == 2
    out = capsys.readouterr().out
    assert out.count("a.bin: moving failed: Connection lost") == 1, out
    assert out.count("b.bin: checksum mismatch") == 1, out
    assert len(out.strip().splitlines()) == 2, out


def test_an_entry_whose_message_ends_another_s_is_still_printed_once(capsys):
    from otto.host.transfer.base import aggregate_transfer

    per_file = {
        Path("a.bin"): Result(status=Status.Error, msg="a.bin: reset"),
        Path("ba.bin"): Result(status=Status.Error, msg="ba.bin: reset"),
    }
    with pytest.raises(typer.Exit) as excinfo:
        render_leaf_value(aggregate_transfer(per_file=per_file))
    assert excinfo.value.exit_code == 2
    assert capsys.readouterr().out.strip().splitlines() == ["a.bin: reset", "ba.bin: reset"]


def test_a_summary_that_says_more_than_its_entries_is_still_printed(capsys):
    per_file = {Path("b.bin"): Result(status=Status.Error, msg="b.bin: reset")}
    with pytest.raises(typer.Exit) as excinfo:
        render_leaf_value(Result(status=Status.Error, value=per_file, msg="1 file failed"))
    assert excinfo.value.exit_code == 2
    out = capsys.readouterr().out
    assert "1 file failed" in out
    assert out.count("b.bin: reset") == 1, out


def test_a_summary_that_only_contains_an_entrys_words_is_still_printed(capsys):
    """An entry's message inside a longer summary does not make the summary a restatement."""
    per_file = {Path("b.bin"): Result(status=Status.Error, msg="timeout")}
    with pytest.raises(typer.Exit) as excinfo:
        render_leaf_value(
            Result(status=Status.Error, value=per_file, msg="transfer failed: timeout on 1 of 5")
        )
    assert excinfo.value.exit_code == 2
    assert "transfer failed: timeout on 1 of 5" in capsys.readouterr().out


def test_command_results_print_nothing_on_ok(capsys):
    render_leaf_value(Results.collect(items=[CommandResult(status=Status.Success, retcode=0)]))
    assert capsys.readouterr().out == ""


def test_command_results_print_per_entry_diagnostics_on_failure(capsys):
    res = Results.collect(
        items=[CommandResult(status=Status.Error, output="", command="x", retcode=3, msg="boom")]
    )
    with pytest.raises(typer.Exit) as excinfo:
        render_leaf_value(res)
    assert excinfo.value.exit_code == 3  # ssh-like: the failing command's own retcode
    assert "boom" in capsys.readouterr().out


def test_plain_value_fallback(capsys):
    assert _exit_code(["third", "party"]) == 0
    assert "third" in capsys.readouterr().out


@dataclasses.dataclass
class _Plain:
    """A dataclass with its own ``__str__`` that does not opt in to ``CliReport``."""

    name: str

    @override
    def __str__(self) -> str:
        return f"kept: {self.name} ssh-ed25519 AAAA"


@dataclasses.dataclass
class _Report(_Plain):
    """The same value, opted in: its ``str()`` is its CLI report."""

    def __otto_cli_report__(self) -> str:
        return str(self)


@pytest.mark.parametrize("policy", [None, RenderPolicy(literal=True)])
def test_a_cli_report_prints_exactly_its_text(capsys, policy):
    """No Rich field dump and no markup: ``[router1]`` survives, whatever the policy."""
    assert isinstance(_Report("x"), CliReport)
    render_leaf_value(_Report("[router1]:2222"), policy)
    assert capsys.readouterr().out == "kept: [router1]:2222 ssh-ed25519 AAAA\n"


def test_a_custom_str_without_the_opt_in_keeps_richs_rendering(capsys):
    """Defining ``__str__`` alone is not the opt-in: Rich still pretty-prints the fields."""
    assert not isinstance(_Plain("x"), CliReport)
    render_leaf_value(_Plain("router1"))
    out = capsys.readouterr().out
    assert "_Plain(" in out
    assert "name='router1'" in out
    assert "kept:" not in out


def test_a_bare_rich_text_still_renders_through_rich():
    """A ``Text`` is a renderable, not a report: its style still reaches the console.

    ``str()`` of a ``Text`` is its plain characters, so only the style tells
    the two renderings apart; the console is a colour terminal for that.
    """
    import rich
    from rich.console import Console
    from rich.text import Text

    console = Console(force_terminal=True, color_system="standard", width=80)
    with console.capture() as cap, pytest.MonkeyPatch.context() as mp:
        mp.setattr(rich, "_console", console)
        render_leaf_value(Text("styled", style="bold red"))
    out = cap.get()
    assert "styled" in out
    assert "\x1b[" in out  # the style survived: escape codes, not a bare str()


def test_none_is_silent_without_a_policy(capsys):
    render_leaf_value(None)
    assert capsys.readouterr().out == ""


def test_none_prints_the_policy_none_message(capsys):
    render_leaf_value(None, RenderPolicy(none_message="done"))
    assert "done" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# A bool return is a predicate: printed as today, exit 0 for True / 1 for False
# ---------------------------------------------------------------------------


def test_true_is_printed_and_returns_normally(capsys):
    render_leaf_value(True)  # must not raise
    assert capsys.readouterr().out.strip() == "True"


def test_false_is_printed_and_exits_one(capsys):
    with pytest.raises(typer.Exit) as excinfo:
        render_leaf_value(False)
    assert excinfo.value.exit_code == 1
    assert capsys.readouterr().out.strip() == "False"


@pytest.mark.parametrize(("value", "code"), [(True, 0), (False, 1)])
def test_registered_leaf_returning_a_bool_sets_the_exit_code(value, code):
    """Any registered leaf, first- or third-party, gets the predicate rule."""
    app = typer.Typer(name="pred-tool")

    @app.command()
    async def check() -> bool:
        return value

    r = DispatchRunner().invoke(app, [])
    assert r.exit_code == code, r.output
    assert str(value) in r.output


@pytest.mark.parametrize(
    ("value", "printed"), [(0, "0\n"), (1, "1\n"), ("", "\n"), ([], "[]\n"), ({}, "{}\n")]
)
def test_only_a_bool_false_is_a_failing_predicate(value, printed, capsys):
    """Falsy non-bools (and ints) keep the plain-value fallback: print, exit 0."""
    render_leaf_value(value)  # must not raise
    assert capsys.readouterr().out == printed


def test_a_successful_result_holding_false_still_exits_zero():
    """A bool INSIDE a Result is data; the Result branch decides the exit code."""
    render_leaf_value(CommandResult(status=Status.Success, parsed=False, command="x", retcode=0))


# ---------------------------------------------------------------------------
# The payload reader takes a command result's output or parsed object
# ---------------------------------------------------------------------------


@pytest.fixture
def warnings_are_errors():
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        yield


@pytest.mark.parametrize(
    "failed",
    [
        CommandResult(status=Status.Failed, output="boom", command="false", retcode=3),
        Results.collect(
            items=[CommandResult(status=Status.Failed, output="boom", command="false", retcode=3)]
        ),
        ShellResult(status=Status.Failed, msg="Row: no match", command="SELECT 1;", output="x"),
    ],
)
def test_a_failed_command_result_renders_without_the_deprecated_read(failed, warnings_are_errors):
    with pytest.raises(typer.Exit) as exited:
        render_leaf_value(failed)
    assert exited.value.exit_code == failed.exit_code


def test_a_successful_app_result_shows_its_text_or_its_parsed_object(capsys, warnings_are_errors):
    render_leaf_value(ShellResult(status=Status.Success, command="c", output="raw text"))
    assert "raw text" in capsys.readouterr().out
    render_leaf_value(
        ShellResult(
            status=Status.Success, command="c", output="1 ann", parsed=[Row(id=1, name="ann")]
        )
    )
    shown = capsys.readouterr().out
    assert "Row(id=1, name='ann')" in shown
    assert "1 ann" not in shown


def test_a_successful_command_result_prints_nothing_more(capsys, warnings_are_errors):
    render_leaf_value(CommandResult(status=Status.Success, output="streamed already", retcode=0))
    assert "streamed already" not in capsys.readouterr().out


def test_a_declined_command_among_a_results_entries_is_announced(capsys, warnings_are_errors):
    declined = NotRunResult(status=Status.NotRun, command="uptime", retcode=-1, host_name="box")
    render_leaf_value(Result(status=Status.Success, value={"box": declined}))
    shown = capsys.readouterr()
    assert "uptime" in shown.out + shown.err


def test_a_derived_results_message_is_not_printed_on_top_of_its_entries(capsys):
    """#1874: collect derives ``msg`` from the failing entries; the CLI prints each once."""
    res = Results.collect(
        items=[
            CommandResult(status=Status.Failed, command="a", retcode=1, msg="a broke"),
            CommandResult(status=Status.Failed, command="b", retcode=1, msg="b broke"),
        ]
    )
    assert res.msg  # derived
    with pytest.raises(typer.Exit) as excinfo:
        render_leaf_value(res)
    assert excinfo.value.exit_code == 1
    out = capsys.readouterr().out
    assert out.count("a broke") == 1
    assert out.count("b broke") == 1
    assert "commands failed" not in out


def test_a_failed_run_with_no_entry_messages_prints_no_derived_summary(capsys):
    """The command's own output already streamed: the CLI adds nothing for it, as before #1874."""
    res = Results.collect(
        items=[CommandResult(status=Status.Failed, command="false", retcode=1, output="")]
    )
    with pytest.raises(typer.Exit) as excinfo:
        render_leaf_value(res)
    assert excinfo.value.exit_code == 1
    assert capsys.readouterr().out == ""
