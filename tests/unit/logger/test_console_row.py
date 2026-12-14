"""A console row of a level and a message is rendered without a table, to the same bytes (#455).

Rich prints a log record as a one-row table, and builds, measures and renders
that table for every record: most of what otto spends on a line of a host's
output. A console that shows the level and the message alone (no ``-t``
timestamps, no ``DEBUG`` path column) needs no measuring, so
``_ConsoleHandler`` renders that row itself, with the calls a table makes for
it. These tests hold the two to the same bytes, on a terminal and off one, at
every width, and prove which records take which path.
"""

import io
import logging
from types import TracebackType

import pytest
from rich.console import Console
from rich.highlighter import NullHighlighter
from rich.logging import RichHandler
from rich.markup import escape
from rich.table import Table

from otto.logger.formatters import capture_exception, format_log_time
from otto.logger.management import _ConsoleHandler
from otto.logger.relay import escape_relayed


class _TableRows(_ConsoleHandler):
    """The reference: every row is the table Rich's own handler builds for it."""

    def _row(self, record, message):
        return RichHandler.render(self, record=record, traceback=None, message_renderable=message)


_LINES = [
    "plain ascii line",
    "",
    "   ",
    " leading and trailing  ",
    "[    0.000000] usb 1-1: new high-speed USB device number 2 using xhci_hcd",
    "x" * 70,
    "x" * 71,
    "x" * 72,
    "word " * 40,
    "y" * 500,
    ("spaces and an_unbroken_token_" + "q" * 300 + " tail ") * 2,
    "tab\tseparated\tfields",
    "progress 10%\rprogress 20%\rprogress 30%",
    "\r10%\r20%",
    "crlf residue\r",
    "\x1b[31mred\x1b[0m and \x1b[1;32mbold green\x1b[0m",
    "bell\x07 backspace\x08 nul\x00 vt\x0b ff\x0c del\x7f",
    "[red]markup-like[/red] lone close [/x] and [",
    "backslash \\[red] and trailing \\",
    "emoji codes :warning: root:x:0:0:root:/root:/bin/bash",
    "GET /index.html POST /api",
    "wide 日本語のテキスト 한국어 中文字符 " * 6,
    "emoji 🎉🚀👨\u200d👩\u200d👧 flags 🇯🇵 " * 8,
    "combining e\u0301 zero\u200bwidth \ufeff bom",
    "undecodable bytes \ufffd\ufffd",
    "line one\nline two",
    "trailing newline\n",
    "\n\n",
]

_WIDTHS = [200, 80, 40, 12, 10, 9, 8, 3, 1]


def _raised() -> "tuple[type[BaseException], BaseException, TracebackType | None]":
    try:
        raise ValueError("boom [red]x[/red]")  # noqa: TRY301 — the test needs a live traceback
    except ValueError as exc:
        return type(exc), exc, exc.__traceback__


def _records() -> list[logging.LogRecord]:
    """Every line as a host's output, a host's command, a plain record and a markup one."""
    records: list[logging.LogRecord] = []

    def add(level: int, msg: str, **extra: object) -> None:
        record = logging.LogRecord("otto.host", level, __file__, 7, msg, None, None)
        record.created = 1_800_000_000.25
        record.__dict__.update(extra)
        records.append(record)

    for line in _LINES:
        relayed = {"markup": True, "emoji": False, "relayed": line}
        add(logging.INFO, f"[yellow]@host > | {escape_relayed(line)}", **relayed)
        add(logging.INFO, f"[bold]@host   | {escape_relayed(line)}", **relayed)
        add(logging.WARNING, line)
        add(logging.ERROR, f"[green]ok[/green] :tada: {escape(line)}", markup=True)
    add(logging.CRITICAL, "critical")
    add(25, "a level with no name of its own")
    failed = logging.LogRecord(
        "otto.host", logging.ERROR, __file__, 7, "it failed\nbadly", None, _raised()
    )
    failed.created = 1_800_000_000.25
    capture_exception(failed)
    records.append(failed)
    return records


def _shown(handler_class: type[_ConsoleHandler], *, terminal: bool, width: int, **shown) -> str:
    out = io.StringIO()
    console = Console(
        file=out,
        width=width,
        force_terminal=terminal,
        color_system="truecolor" if terminal else None,
    )
    handler = handler_class(
        level="DEBUG",
        console=console,
        markup=False,
        highlighter=NullHighlighter(),
        enable_link_path=False,
        log_time_format=format_log_time,
        omit_repeated_times=False,
        **shown,
    )
    for record in _records():
        handler.handle(record)
    return out.getvalue()


@pytest.mark.parametrize("terminal", [False, True], ids=["pipe", "terminal"])
@pytest.mark.parametrize("width", _WIDTHS)
@pytest.mark.parametrize(
    "shown",
    [
        {"show_time": False, "show_path": False},
        {"show_time": True, "show_path": False},
        {"show_time": False, "show_path": True},
        {"show_time": False, "show_path": False, "show_level": False},
    ],
    ids=["level", "time-level", "level-path", "message-only"],
)
def test_a_row_is_the_bytes_of_the_table_row(terminal, width, shown):
    """Styles, wrapping, padding and the traceback under the last row: all as the table's."""
    ours = _shown(_ConsoleHandler, terminal=terminal, width=width, **shown)
    table = _shown(_TableRows, terminal=terminal, width=width, **shown)
    assert ours == table


def _tables_rendered(monkeypatch, *, width: int = 120, **shown) -> int:
    """How many tables one host output line costs a console built with *shown*."""
    rendered: list[Table] = []
    stock = Table.__rich_console__

    def counting(self, console, options):
        rendered.append(self)
        return stock(self, console, options)

    monkeypatch.setattr(Table, "__rich_console__", counting)
    console = Console(file=io.StringIO(), width=width, force_terminal=False, color_system=None)
    handler = _ConsoleHandler(
        level="DEBUG",
        console=console,
        markup=False,
        highlighter=NullHighlighter(),
        log_time_format=format_log_time,
        omit_repeated_times=False,
        **shown,
    )
    record = logging.LogRecord(
        "otto.host", logging.INFO, __file__, 7, "[yellow]@host > | a line", None, None
    )
    record.__dict__.update(markup=True, emoji=False, relayed="a line")
    handler.handle(record)
    # Whatever the width wrapped it to, the line was printed.
    assert "@host>|aline" in "".join(console.file.getvalue().split())
    return len(rendered)


def test_a_level_and_message_row_builds_no_table(monkeypatch):
    assert _tables_rendered(monkeypatch, show_time=False, show_path=False) == 0


@pytest.mark.parametrize(
    "shown",
    [
        {"show_time": True, "show_path": False},
        {"show_time": False, "show_path": True},
        {"show_time": False, "show_path": False, "show_level": False},
        {},
    ],
    ids=["time", "path", "no-level", "rich-defaults"],
)
def test_a_row_with_another_column_is_still_the_table(monkeypatch, shown):
    """A time or a path column is measured from its text, which only the table does."""
    assert _tables_rendered(monkeypatch, **shown) == 1


def test_a_console_too_narrow_for_the_message_is_still_the_table(monkeypatch):
    """With no column left for the message the table shrinks its columns; the row does not."""
    assert _tables_rendered(monkeypatch, width=9, show_time=False, show_path=False) == 1
    assert _tables_rendered(monkeypatch, width=10, show_time=False, show_path=False) == 0


def test_a_level_name_that_is_not_plain_ascii_is_still_the_table(monkeypatch):
    """The level column is as wide as its text, which the row knows only for printable ASCII."""
    monkeypatch.setattr(
        _ConsoleHandler,
        "get_level_text",
        lambda _self, _record: __import__("rich.text").text.Text("情報"),
    )
    assert _tables_rendered(monkeypatch, show_time=False, show_path=False) == 1
