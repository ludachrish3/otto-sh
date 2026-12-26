"""A console row is rendered without a table, to the same bytes (#455).

Rich prints a log record as a one-row table, and builds, measures and renders
that table for every record: most of what otto spends on a line of a host's
output. A table measures its cells to size its columns, and otto's rows need
no measuring: the time (``-t``), the level and the path (``DEBUG``) are one
line of printable ASCII each, as wide as they are long, and the message takes
the rest. So ``_ConsoleHandler`` renders the row itself, with the calls a
table makes for it. These tests hold the two to the same bytes, on a terminal
and off one, at every width and column layout, and prove which records take
which path.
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
    """The cells and layouts a row keeps are the process's: each test starts and ends with none."""
    management._CELL_MEMO.clear()
    management._ROW_MATCHES.clear()
    yield
    management._CELL_MEMO.clear()
    management._ROW_MATCHES.clear()


def _probe_layout(handler: _ConsoleHandler, record: "logging.LogRecord | None" = None) -> None:
    """Print a first row of *handler*'s layout, then forget it was printed and what it kept.

    The first row of a layout renders Rich's table to check the row against it
    (``_LogRow.matches``); a test that counts what a row costs counts a later
    row's, which is every row of a run but one per layout.
    """
    handler.handle(record or _host_line("probe"))
    handler.console.file.seek(0)
    handler.console.file.truncate()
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

# The last width with no column left for the message and the first with one: 9 and 10 for a row
# with a level, 31 and 32 with a path as well, 37 and 38 with a time and a level, 50 and 51 with
# a time and a path, 59 and 60 with all three.
_WIDTHS = [200, 80, 60, 59, 51, 50, 40, 38, 37, 32, 31, 12, 10, 9, 8, 3, 1]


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
    # What the path column is made of: no line number, no file, a name that is not ASCII.
    add(logging.INFO, "logged from line 0")
    records[-1].lineno = 0
    add(logging.INFO, "logged from no file")
    records[-1].pathname = ""
    add(logging.INFO, "logged from a directory")
    records[-1].pathname = "/srv/lib/"
    add(logging.INFO, "logged from a file whose name is not ASCII")
    records[-1].pathname = "/srv/模块.py"
    add(logging.INFO, "logged from a file whose name holds a space and a tab")
    records[-1].pathname = "/srv/my module\t.py"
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
        omit_repeated_times=False,
        **{"log_time_format": format_log_time, **shown},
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
        {"show_time": True, "show_path": True},
        {"show_time": False, "show_path": False, "show_level": False},
        {"show_time": True, "show_path": True, "show_level": False},
    ],
    ids=["level", "time-level", "level-path", "time-level-path", "message-only", "time-path"],
)
def test_a_row_is_the_bytes_of_the_table_row(terminal, width, shown):
    """Styles, wrapping, padding and the traceback under the last row: all as the table's."""
    ours = _shown(_ConsoleHandler, terminal=terminal, width=width, **shown)
    table = _shown(_TableRows, terminal=terminal, width=width, **shown)
    assert ours == table
    # The bytes are the row's own: every layout it printed was found to match the table.
    assert all(management._ROW_MATCHES.values())


def _tables_rendered(monkeypatch, record=None, *, width: int = 120, **shown) -> int:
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
    shown = {
        "enable_link_path": False,
        "log_time_format": format_log_time,
        "omit_repeated_times": False,
        **shown,
    }
    handler = _ConsoleHandler(
        level="DEBUG", console=console, markup=False, highlighter=NullHighlighter(), **shown
    )
    _probe_layout(handler, record)
    rendered.clear()
    handler.handle(record or _host_line())
    assert console.file.getvalue().strip()
    return len(rendered)


@pytest.mark.parametrize(
    "shown",
    [
        {"show_time": False, "show_path": False},
        {"show_time": True, "show_path": False},
        {"show_time": False, "show_path": True},
        {"show_time": True, "show_path": True},
        {"show_time": False, "show_path": False, "show_level": False},
    ],
    ids=["level", "time", "path", "time-path", "no-level"],
)
def test_a_row_builds_no_table(monkeypatch, shown):
    """The default console, ``-t`` and ``--log-level DEBUG``: none measures a cell."""
    assert _tables_rendered(monkeypatch, **shown) == 0


@pytest.mark.parametrize(
    "shown",
    [
        {"show_time": True, "show_path": False, "omit_repeated_times": True},
        {"show_time": True, "show_path": False, "log_time_format": "[%x %X]"},
        {"show_time": False, "show_path": True, "enable_link_path": True},
        {"show_time": True, "show_path": False, "log_time_format": lambda _when: Text("時刻")},
        {"show_time": True, "show_path": False, "log_time_format": lambda _when: Text("")},
        {"show_time": True, "show_path": False, "log_time_format": lambda _when: Text("a\tb")},
    ],
    ids=["times-omitted", "strftime", "linked-path", "wide-time", "empty-time", "tab-in-time"],
)
def test_a_row_rich_alone_knows_how_to_fill_is_still_the_table(monkeypatch, shown):
    """What a repeated time shows, a linked path, and a cell whose width is not its length."""
    assert _tables_rendered(monkeypatch, **shown) == 1


def test_rich_s_own_defaults_are_still_the_table(monkeypatch):
    """A handler told nothing of its columns shows what Rich's shows."""
    rendered: list[Table] = []
    stock = Table.__rich_console__

    def counting(self, console, options):
        rendered.append(self)
        return stock(self, console, options)

    monkeypatch.setattr(Table, "__rich_console__", counting)
    console = Console(file=io.StringIO(), width=120, height=25, force_terminal=False)
    _ConsoleHandler(console=console).handle(_host_line())
    assert len(rendered) == 1


def test_a_formatter_s_date_format_is_still_the_table(monkeypatch):
    """Rich lets a formatter's ``datefmt`` replace the time format; the row leaves that to it."""
    rendered: list[Table] = []
    stock = Table.__rich_console__

    def counting(self, console, options):
        rendered.append(self)
        return stock(self, console, options)

    monkeypatch.setattr(Table, "__rich_console__", counting)
    console = Console(file=io.StringIO(), width=120, height=25, force_terminal=False)
    handler = _handler(_ConsoleHandler, console, show_time=True)
    handler.setFormatter(logging.Formatter(datefmt="%H:%M"))
    handler.handle(_host_line())
    assert len(rendered) == 1
    assert "] INFO" not in console.file.getvalue()


def test_a_path_that_is_not_plain_ascii_is_still_the_table(monkeypatch):
    record = _host_line()
    record.pathname = "/srv/模块.py"
    assert _tables_rendered(monkeypatch, record, show_time=False, show_path=True) == 1


@pytest.mark.parametrize(
    ("shown", "narrowest"),
    [
        ({"show_time": False, "show_path": False}, 10),
        ({"show_time": True, "show_path": False}, 38),
        ({"show_time": False, "show_path": True}, 32),
        ({"show_time": True, "show_path": True}, 60),
    ],
    ids=["level", "time-level", "level-path", "time-level-path"],
)
def test_a_console_too_narrow_for_the_message_is_still_the_table(monkeypatch, shown, narrowest):
    """With no column left for the message the table shrinks its columns; the row does not."""
    assert _tables_rendered(monkeypatch, width=narrowest - 1, **shown) == 1
    assert _tables_rendered(monkeypatch, width=narrowest, **shown) == 0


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
    rendered: list[str] = []
    stock = Text.render

    def counting(self, *args, **kwargs):
        rendered.append(self.plain)
        return stock(self, *args, **kwargs)

    monkeypatch.setattr(Text, "render", counting)
    console = Console(
        file=io.StringIO(),
        width=120,
        height=25,
        force_terminal=True,
        color_system="truecolor",
        no_color=False,
    )
    handler = _handler(_ConsoleHandler, console)
    _probe_layout(handler)
    rendered.clear()
    for number in range(5):
        handler.handle(_host_line(f"line {number}"))
    handler.handle(_host_line("a warning", logging.WARNING))
    handler.handle(_host_line("line 6"))
    assert len([plain for plain in rendered if plain.startswith("INFO")]) == 1
    assert len([plain for plain in rendered if plain.startswith("WARN")]) == 1
    assert len([plain for plain in rendered if plain.startswith("@host")]) == 7
    assert console.file.getvalue().count("INFO") == 6


def _retheme_the_level(console: Console) -> None:
    console.push_theme(Theme({"logging.level.info": "bold red on white"}))


def _retheme_the_column(console: Console) -> None:
    console.push_theme(Theme({"log.level": "on blue", "log.message": "italic"}))


def _retheme_the_padding(console: Console) -> None:
    console.push_theme(Theme({"none": "on red"}))


def _narrow(console: Console) -> None:
    console.width = 31


def _no_color(console: Console) -> None:
    console.no_color = True


def _legacy_windows(console: Console) -> None:
    console.legacy_windows = True


@pytest.mark.parametrize("terminal", [False, True], ids=["pipe", "terminal"])
@pytest.mark.parametrize(
    "change",
    [
        _retheme_the_level,
        _retheme_the_column,
        _retheme_the_padding,
        _narrow,
        _no_color,
        _legacy_windows,
    ],
)
@pytest.mark.parametrize(
    "shown", [{}, {"show_time": True, "show_path": True}], ids=["level", "time-level-path"]
)
def test_a_console_that_changes_between_records_never_shows_a_kept_cell(terminal, change, shown):
    """A theme, a width or a colour switch changed mid-run shows in the next row."""
    printed: list[str] = []
    for handler_class in (_ConsoleHandler, _TableRows):
        console = Console(
            file=io.StringIO(),
            width=80,
            height=25,
            force_terminal=terminal,
            color_system="truecolor" if terminal else None,
            no_color=False,
        )
        handler = _handler(handler_class, console, **shown)
        handler.handle(_host_line("before"))
        change(console)
        handler.handle(_host_line("after " * 30))
        if change in (_retheme_the_level, _retheme_the_column, _retheme_the_padding):
            console.pop_theme()
        handler.handle(_host_line("and back"))
        printed.append(console.file.getvalue())
    assert printed[0] == printed[1]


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


@pytest.mark.parametrize(
    "shown",
    [
        {"show_time": False, "show_path": False},
        {"show_time": True, "show_path": False},
        {"show_time": False, "show_path": True},
        {"show_time": True, "show_path": True},
    ],
    ids=["level", "time", "path", "time-path"],
)
def test_a_row_of_text_is_rendered_without_rich_s_cell_padding(monkeypatch, shown):
    """A cell that is text is wrapped and cut to its column directly, not through a ``Padding``."""
    from rich.padding import Padding

    padded: list[object] = []
    stock = Padding.__rich_console__

    def counting(self, console, options):
        padded.append(self.renderable)
        return stock(self, console, options)

    monkeypatch.setattr(Padding, "__rich_console__", counting)
    console = Console(file=io.StringIO(), width=120, height=25, force_terminal=False)
    handler = _handler(_ConsoleHandler, console, **shown)
    _probe_layout(handler)
    padded.clear()
    handler.handle(_host_line("word " * 60))
    assert padded == []
    assert console.file.getvalue().count("word") == 60


def _a_time_with_settings_of_its_own(**settings):
    def time_text(when) -> Text:
        return Text(f"[{when:%H:%M:%S}]", **settings)

    return time_text


@pytest.mark.parametrize("terminal", [False, True], ids=["pipe", "terminal"])
@pytest.mark.parametrize("width", [80, 30, 21, 20])
@pytest.mark.parametrize(
    "settings",
    [
        {"justify": "right"},
        {"overflow": "crop"},
        {"no_wrap": True},
        {"tab_size": 3},
        {"end": ""},
        {"style": "bold red"},
    ],
    ids=lambda settings: next(iter(settings)),
)
def test_a_cell_whose_text_has_settings_of_its_own_is_the_bytes_of_the_table_s(
    terminal, width, settings
):
    """A text that says how it is justified, cut or ended is rendered as Rich renders it."""
    shown = {"show_time": True, "log_time_format": _a_time_with_settings_of_its_own(**settings)}
    ours = _shown(_ConsoleHandler, terminal=terminal, width=width, **shown)
    assert ours == _shown(_TableRows, terminal=terminal, width=width, **shown)


def _wraps(monkeypatch, line: str, *, width: int = 120, **shown) -> list[str]:
    """The texts Rich was asked to wrap while one host line was printed."""
    wrapped: list[str] = []
    stock = Text.wrap

    def counting(self, *args, **kwargs):
        wrapped.append(self.plain)
        return stock(self, *args, **kwargs)

    monkeypatch.setattr(Text, "wrap", counting)
    console = Console(file=io.StringIO(), width=width, height=25, force_terminal=False)
    handler = _handler(_ConsoleHandler, console, **shown)
    _probe_layout(handler)
    wrapped.clear()
    handler.handle(_host_line(line))
    assert line[:3] in console.file.getvalue()
    return wrapped


@pytest.mark.parametrize(
    "shown",
    [{}, {"show_time": True}, {"show_path": True}, {"show_time": True, "show_path": True}],
    ids=["level", "time", "path", "time-path"],
)
def test_a_line_of_plain_ascii_that_fits_its_column_is_not_wrapped(monkeypatch, shown):
    """Nothing is searched for a place to break a line that needs no break."""
    assert _wraps(monkeypatch, "usb 1-1: new high-speed USB device", **shown) == []


@pytest.mark.parametrize(
    "line",
    ["x" * 200, "tab\there", "wide 日本語", "accent e\u0301", "nbsp\xa0"],
    ids=["too-long", "tab", "wide", "combining", "not-ascii"],
)
def test_a_line_that_may_need_a_break_is_wrapped_by_rich(monkeypatch, line):
    """A line longer than its column, or whose width is not its length, is Rich's to wrap."""
    assert _wraps(monkeypatch, line) == [f"@host > | {line}"]


@pytest.mark.parametrize("terminal", [False, True], ids=["pipe", "terminal"])
@pytest.mark.parametrize(
    "shown",
    [
        {"show_time": False, "show_path": False},
        {"show_time": True, "show_path": False},
        {"show_time": False, "show_path": True},
        {"show_time": True, "show_path": True},
    ],
    ids=["level", "time", "path", "time-path"],
)
def test_a_line_as_long_as_its_column_and_one_either_side_are_the_table_s_bytes(terminal, shown):
    """The last line that fits, the first that does not, and trailing blanks at that edge."""

    def printed(handler_class: type[_ConsoleHandler]) -> str:
        console = Console(
            file=io.StringIO(),
            width=100,
            height=25,
            force_terminal=terminal,
            color_system="truecolor" if terminal else None,
            no_color=False,
        )
        handler = _handler(handler_class, console, **shown)
        # The prefix is ten characters; the message column is 91 wide at most and 41 at least.
        for length in range(25, 85):
            handler.handle(_host_line("x" * length))
            handler.handle(_host_line("x" * (length - 3) + "   "))
            handler.handle(_host_line("word " * (length // 5) + "y" * (length % 5)))
        return console.file.getvalue()

    assert printed(_ConsoleHandler) == printed(_TableRows)


def test_a_message_of_one_line_is_not_copied_to_be_split(monkeypatch):
    """A message is split into a row per line; one with no newline is its own one row."""
    split: list[str] = []
    stock = Text.split

    def counting(self, *args, **kwargs):
        split.append(self.plain)
        return stock(self, *args, **kwargs)

    monkeypatch.setattr(Text, "split", counting)
    console = Console(file=io.StringIO(), width=120, height=25, force_terminal=False)
    handler = _handler(_ConsoleHandler, console)
    _probe_layout(handler)
    split.clear()
    handler.handle(_host_line("one line"))
    assert split == []
    two = logging.LogRecord("otto.host", logging.INFO, __file__, 7, "one\ntwo", None, None)
    handler.handle(two)
    assert split[0] == "one\ntwo"
    assert console.file.getvalue().count("INFO") == 3


def _wider_padding(monkeypatch) -> None:
    """Make Rich's log table pad its columns with two blanks, not one: a Rich laid out otherwise."""
    stock = RichHandler.render

    def wider(self, **kwargs):
        table = stock(self, **kwargs)
        table.padding = (0, 2)
        return table

    monkeypatch.setattr(RichHandler, "render", wider)


@pytest.mark.parametrize("terminal", [False, True], ids=["pipe", "terminal"])
@pytest.mark.parametrize(
    "shown",
    [
        {"show_time": False, "show_path": False},
        {"show_time": True, "show_path": True},
        {"show_time": False, "show_path": True},
    ],
    ids=["level", "time-level-path", "level-path"],
)
def test_a_rich_that_lays_out_a_row_otherwise_is_followed(monkeypatch, terminal, shown):
    """The row is Rich's table's because a probe says so, not because Rich is the version it was."""
    _wider_padding(monkeypatch)
    ours = _shown(_ConsoleHandler, terminal=terminal, width=80, **shown)
    table = _shown(_TableRows, terminal=terminal, width=80, **shown)
    assert ours == table
    assert management._ROW_MATCHES
    assert not any(management._ROW_MATCHES.values())


def test_a_layout_is_probed_once_and_its_later_rows_build_no_table(monkeypatch):
    """The probe renders a table per probe message for the first row of a layout, then never.

    A console width the process has not printed at is a layout of its own.
    """
    tables: list[Table] = []
    stock = Table.__rich_console__

    def counting(self, console, options):
        tables.append(self)
        return stock(self, console, options)

    monkeypatch.setattr(Table, "__rich_console__", counting)
    console = Console(file=io.StringIO(), width=120, height=25, force_terminal=False)
    handler = _handler(_ConsoleHandler, console, show_time=True, show_path=True)
    counts = []
    for width in (120, 120, 120, 90, 90, 120):
        console.width = width
        tables.clear()
        handler.handle(_host_line("a line"))
        counts.append(len(tables))
    probes = len(management._probe_messages(120))
    assert counts == [probes, 0, 0, probes, 0, 0]
    assert list(management._ROW_MATCHES.values()) == [True, True]
