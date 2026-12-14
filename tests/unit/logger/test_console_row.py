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
from rich.text import Text
from rich.theme import Theme

from otto.logger import management
from otto.logger.formatters import capture_exception, format_log_time
from otto.logger.management import _ConsoleHandler
from otto.logger.relay import escape_relayed


@pytest.fixture(autouse=True)
def _no_cell_kept_from_another_test():
    """The cells a row keeps are the process's: each test starts and ends with none."""
    management._CELL_MEMO.clear()
    yield
    management._CELL_MEMO.clear()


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
        no_color=False,
        height=25,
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
    console = Console(
        file=io.StringIO(), width=width, height=25, force_terminal=False, color_system=None
    )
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


def _handler(handler_class: type[_ConsoleHandler], console: Console, **shown) -> _ConsoleHandler:
    shown = {"show_time": False, "show_path": False, **shown}
    return handler_class(
        level="DEBUG",
        console=console,
        markup=False,
        highlighter=NullHighlighter(),
        enable_link_path=False,
        log_time_format=format_log_time,
        omit_repeated_times=False,
        **shown,
    )


def _host_line(text: str = "a line", level: int = logging.INFO) -> logging.LogRecord:
    record = logging.LogRecord(
        "otto.host", level, __file__, 7, f"[yellow]@host > | {text}", None, None
    )
    record.created = 1_800_000_000.25
    record.__dict__.update(markup=True, emoji=False, relayed=text)
    return record


def test_the_level_cell_is_rendered_once_for_a_run_of_records(monkeypatch):
    """Every line a host prints carries the same level: its cell is rendered for the first."""
    wrapped: list[str] = []
    stock = Text.wrap

    def counting(self, *args, **kwargs):
        wrapped.append(self.plain)
        return stock(self, *args, **kwargs)

    monkeypatch.setattr(Text, "wrap", counting)
    console = Console(
        file=io.StringIO(),
        width=120,
        force_terminal=True,
        color_system="truecolor",
        no_color=False,
        height=25,
    )
    handler = _handler(_ConsoleHandler, console)
    for number in range(5):
        handler.handle(_host_line(f"line {number}"))
    handler.handle(_host_line("a warning", logging.WARNING))
    handler.handle(_host_line("line 6"))
    assert wrapped.count("INFO    ") == 1
    assert len([plain for plain in wrapped if plain.startswith("WARN")]) == 1
    assert console.file.getvalue().count("INFO") == 6


def _retheme_the_level(console: Console) -> None:
    console.push_theme(Theme({"logging.level.info": "bold red on white"}))


def _retheme_the_column(console: Console) -> None:
    console.push_theme(Theme({"log.level": "on blue", "log.message": "italic"}))


def _narrow(console: Console) -> None:
    console.width = 31


def _no_color(console: Console) -> None:
    console.no_color = True


def _legacy_windows(console: Console) -> None:
    console.legacy_windows = True


@pytest.mark.parametrize("terminal", [False, True], ids=["pipe", "terminal"])
@pytest.mark.parametrize(
    "change", [_retheme_the_level, _retheme_the_column, _narrow, _no_color, _legacy_windows]
)
def test_a_console_that_changes_between_records_never_shows_a_kept_cell(terminal, change):
    """A theme, a width or a colour switch changed mid-run shows in the next row."""
    shown: list[str] = []
    for handler_class in (_ConsoleHandler, _TableRows):
        console = Console(
            file=io.StringIO(),
            width=80,
            height=25,
            force_terminal=terminal,
            color_system="truecolor" if terminal else None,
            no_color=False,
        )
        handler = _handler(handler_class, console)
        handler.handle(_host_line("before"))
        change(console)
        handler.handle(_host_line("after"))
        if change in (_retheme_the_level, _retheme_the_column):
            console.pop_theme()
        handler.handle(_host_line("and back"))
        shown.append(console.file.getvalue())
    assert shown[0] == shown[1]


def test_two_consoles_in_one_process_each_show_their_own_cell():
    """The kept cells are the process's, so what one console rendered is never another's row."""
    consoles = {
        "truecolor": {"force_terminal": True, "color_system": "truecolor", "width": 80},
        "standard": {"force_terminal": True, "color_system": "standard", "width": 80},
        "themed": {
            "force_terminal": True,
            "color_system": "truecolor",
            "width": 80,
            "theme": Theme({"logging.level.info": "green"}),
        },
        "pipe": {"force_terminal": False, "color_system": None, "width": 80},
        "wide": {"force_terminal": True, "color_system": "truecolor", "width": 100},
    }

    def shown(handler_class: type[_ConsoleHandler]) -> list[str]:
        made = [
            Console(file=io.StringIO(), no_color=False, height=25, **options)
            for options in consoles.values()
        ]
        handlers = [_handler(handler_class, console) for console in made]
        for _ in range(2):
            for handler in handlers:
                handler.handle(_host_line())
        return [console.file.getvalue() for console in made]

    ours = shown(_ConsoleHandler)
    assert ours == shown(_TableRows)
    truecolor, _standard, themed, pipe, wide = ours
    assert len({truecolor, themed, pipe, wide}) == 4
