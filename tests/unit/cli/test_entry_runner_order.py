"""``run_entry`` shows a run's output in the order otto produced it.

Otto's log records reach the console on a listener thread, and what a command
prints is written on the thread that prints it. In a shell the stream proxies
put both on one queue, so the terminal shows them in order. The runner's
capture is not the process's own stream, so without help the proxies write a
command's output straight to it, and a log line the listener had not yet
written lands after output produced later: a test comparing the capture then
fails only when the listener is slow. These tests hold the listener back on
purpose, so the order they read never depends on timing.
"""

import logging
import threading

import pytest
import typer

from otto.cli import main as cli_main
from otto.logger import management
from tests._fixtures.entry_runner import in_shell_order, run_entry
from tests._fixtures.held_console import HOLD_LIMIT_SECONDS, HoldUntilDirectPrint


@pytest.fixture(autouse=True)
def _clean_management():
    management.reset()
    yield
    management.reset()


def _log_then_print(tmp_path) -> None:
    """Stand in for an otto command: install the CLI's sinks, log a line, then print two.

    The console's sinks are held (:class:`HoldUntilDirectPrint`) until both
    prints have returned, so the order read from the capture never depends on
    how fast either thread runs: output that skips the queue always lands
    first, and output that joins it always lands behind the line.
    """
    management.init_cli_logging(xdir=tmp_path, log_level="INFO", keep_days=7)
    output_dir = tmp_path / "run"
    output_dir.mkdir(parents=True, exist_ok=True)
    management.install_sinks(output_dir, proxy_streams=True)
    listener = management._state.listener
    assert listener is not None
    printed = threading.Event()
    hold = HoldUntilDirectPrint(printed, threading.Event(), HOLD_LIMIT_SECONDS)
    listener.handlers = (hold, *listener.handlers)
    logging.getLogger("otto").info("logged first")
    typer.echo("printed second")
    typer.echo("printed to stderr third", err=True)
    printed.set()


@pytest.fixture
def entry_logs_then_prints(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(cli_main, "entry", lambda **_: _log_then_print(tmp_path))


def test_a_log_line_is_captured_before_the_output_printed_after_it(
    entry_logs_then_prints, monkeypatch
):
    result = run_entry(monkeypatch, ["anything"])

    assert result.exception is None, result.exception
    out = result.output
    assert out.index("logged first") < out.index("printed second"), out


def test_each_stream_still_gets_only_its_own_text(entry_logs_then_prints, monkeypatch):
    result = run_entry(monkeypatch, ["anything"])

    assert "printed second" in result.stdout
    assert "printed second" not in result.stderr
    assert "printed to stderr third" in result.stderr
    assert "printed to stderr third" not in result.stdout


def test_without_the_runners_help_the_output_overtakes_the_line(tmp_path, monkeypatch):
    """The control: a bare runner's capture gets the output first, so the test above can fail."""
    from typer.testing import CliRunner

    app = typer.Typer()

    @app.command()
    def bare() -> None:
        try:
            _log_then_print(tmp_path)
        finally:
            management.drain_log_queue()

    out = CliRunner().invoke(app, []).output

    assert out.index("printed second") < out.index("logged first"), out


def test_the_helper_alone_gives_a_capture_that_order(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    app = typer.Typer()

    @app.command()
    def through_the_helper() -> None:
        in_shell_order(monkeypatch, lambda: _log_then_print(tmp_path))

    out = CliRunner().invoke(app, []).output

    assert out.index("logged first") < out.index("printed second"), out


def test_the_root_app_runner_keeps_the_same_order(tmp_path, monkeypatch):
    """``invoke_app`` runs the root app through the same helper as ``run_entry``."""
    from tests._fixtures.example_project import invoke_app

    app = typer.Typer()

    @app.command()
    def root() -> None:
        _log_then_print(tmp_path)

    monkeypatch.setattr(cli_main, "app", app)

    result = invoke_app()

    assert result.exit_code == 0, (result.output, result.exception)
    out = result.output
    assert out.index("logged first") < out.index("printed second"), out


@pytest.mark.parametrize("code", [0, 2])
def test_a_drain_that_gives_up_fails_a_command_that_exits(monkeypatch, code: int):
    """A command always leaves through ``SystemExit``; an incomplete capture still fails."""
    import sys

    monkeypatch.setattr(management, "drain_log_queue", lambda *_: False)

    with pytest.raises(AssertionError, match="not written out"):
        in_shell_order(monkeypatch, lambda: sys.exit(code))


def test_a_drain_that_gives_up_leaves_the_commands_own_error_alone(monkeypatch):
    monkeypatch.setattr(management, "drain_log_queue", lambda *_: False)

    def body() -> None:
        raise LookupError("the command's own failure")

    with pytest.raises(LookupError):
        in_shell_order(monkeypatch, body)


def test_a_drain_that_gives_up_fails_a_command_that_returns(monkeypatch):
    monkeypatch.setattr(management, "drain_log_queue", lambda *_: False)

    with pytest.raises(AssertionError, match="not written out"):
        in_shell_order(monkeypatch, lambda: None)
