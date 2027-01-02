"""A log record renders Rich markup only when it opts in with ``extra={"markup": True}`` (#697).

Driven through the real fan-out: :func:`otto.logger.management.init_cli_logging`
plus :func:`~otto.logger.management.create_output_dir` install the console
handler, queue, listener and the :class:`~otto.logger.formatters.RichFormatter`
file sinks the CLI uses, and each test reads back what the console,
``console.log`` and ``verbose.log`` actually show.
"""

import io
import logging
import re

import pytest

from otto.logger import formatters, management
from otto.logger.formatters import RichFormatter
from otto.logger.relay import escape_relayed, log_relayed

_ANSI = re.compile(r"\x1b\[[0-9;]*m")

# Brackets Rich would read as tags (an open, a stray close, a bracketed word),
# and a trailing backslash: a record that does not opt in shows all of it.
_PLAIN = "[red]x [/y] [conn=0, chan=1] root:x:0:0 \\"


@pytest.fixture(autouse=True)
def _clean_management():
    management.reset()
    yield
    management.reset()


def _log_and_read(tmp_path, monkeypatch, emit) -> dict[str, str]:
    """Run *emit* under the CLI's sinks and return what each one shows, ANSI stripped."""
    from otto.console import CONSOLE

    console = io.StringIO()
    monkeypatch.setattr(CONSOLE, "_file", console)
    management.init_cli_logging(xdir=tmp_path, log_level="INFO", keep_days=7)
    out = management.create_output_dir("test")
    emit()
    management.reset()  # drain the listener into every sink
    return {
        "console": _ANSI.sub("", console.getvalue()),
        "console.log": (out / "console.log").read_text(),
        "verbose.log": (out / "verbose.log").read_text(),
    }


def test_a_plain_record_is_shown_exactly_as_written(tmp_path, monkeypatch):
    sinks = _log_and_read(tmp_path, monkeypatch, lambda: logging.getLogger("otto").info(_PLAIN))
    for sink, text in sinks.items():
        assert _PLAIN in text, (sink, text)


def test_a_plain_record_keeps_its_emoji_codes(tmp_path, monkeypatch):
    """No markup pass, so no ``:emoji:`` substitution either, on any sink."""
    sinks = _log_and_read(
        tmp_path, monkeypatch, lambda: logging.getLogger("otto").info("done :thumbs_up: now")
    )
    for sink, text in sinks.items():
        assert "done :thumbs_up: now" in text, (sink, text)


def test_an_opted_in_record_is_styled(tmp_path, monkeypatch):
    def emit() -> None:
        logging.getLogger("otto").info("[bold]ok[/bold] fine", extra={"markup": True})

    sinks = _log_and_read(tmp_path, monkeypatch, emit)
    for sink, text in sinks.items():
        assert "ok fine" in text, (sink, text)
        assert "[bold]" not in text, (sink, text)


def test_an_opted_in_record_substitutes_emoji_codes(tmp_path, monkeypatch):
    def emit() -> None:
        logging.getLogger("otto").info("[bold]ok[/bold] :thumbs_up:", extra={"markup": True})

    sinks = _log_and_read(tmp_path, monkeypatch, emit)
    for sink, text in sinks.items():
        assert "ok \U0001f44d" in text, (sink, text)
        assert ":thumbs_up:" not in text, (sink, text)


def test_an_opted_in_record_can_turn_the_emoji_pass_off(tmp_path, monkeypatch):
    def emit() -> None:
        logging.getLogger("otto").info(
            "[bold]ok[/bold] :thumbs_up:", extra={"markup": True, "emoji": False}
        )

    sinks = _log_and_read(tmp_path, monkeypatch, emit)
    for sink, text in sinks.items():
        assert "ok :thumbs_up:" in text, (sink, text)


def test_an_opted_in_record_carries_its_style_on_the_console(tmp_path, monkeypatch):
    """The console's own render of the record: the style is a span, not text."""
    management.init_cli_logging(xdir=tmp_path, log_level="INFO", keep_days=7)
    handler = management._state.console_handler
    assert handler is not None
    styled = logging.LogRecord("otto", logging.INFO, __file__, 1, "[bold]ok[/bold]", None, None)
    styled.markup = True
    rendered = handler.render_message(styled, styled.getMessage())
    assert rendered.plain == "ok"
    assert [(s.start, s.end, str(s.style)) for s in rendered.spans] == [(0, 2, "bold")]

    plain = logging.LogRecord("otto", logging.INFO, __file__, 1, "[bold]ok[/bold]", None, None)
    rendered = handler.render_message(plain, plain.getMessage())
    assert rendered.plain == "[bold]ok[/bold]"
    assert rendered.spans == []


def test_a_relayed_line_keeps_the_relayed_text_on_every_sink(tmp_path, monkeypatch):
    def emit() -> None:
        log_relayed(
            logging.getLogger("otto"), logging.INFO, "[bold]@h[/] ", "[red]dev root:x:0:0 :warning:"
        )

    sinks = _log_and_read(tmp_path, monkeypatch, emit)
    for sink, text in sinks.items():
        assert "@h [red]dev root:x:0:0 :warning:" in text, (sink, text)
        assert "\\[" not in text, (sink, text)


def test_a_third_party_record_is_shown_as_written(tmp_path, monkeypatch):
    message = "channel [conn=0, chan=1] closed: [red]x [/y]"
    sinks = _log_and_read(
        tmp_path, monkeypatch, lambda: logging.getLogger("asyncssh").warning(message)
    )
    for sink, text in sinks.items():
        assert message in text, (sink, text)


@pytest.mark.parametrize("rich", [False, True])
def test_the_file_formatter_leaves_a_plain_record_untouched(rich):
    formatter = RichFormatter(fmt="{message}")
    formatter.rich = rich
    record = logging.LogRecord("otto", logging.INFO, __file__, 1, _PLAIN, None, None)
    assert formatter.format(record) == _PLAIN
    assert record.msg == _PLAIN


def test_the_file_formatter_renders_an_opted_in_record():
    formatter = RichFormatter(fmt="{message}")
    record = logging.LogRecord("otto", logging.INFO, __file__, 1, "[bold]ok[/bold]", None, None)
    record.markup = True
    first = formatter.format(record)
    assert first.rstrip("\n") == "ok"
    # The record is restored, so the second file renders the same thing.
    assert record.msg == "[bold]ok[/bold]"
    assert formatter.format(record) == first


def _count_markup_renders(monkeypatch) -> list[str]:
    """Record every message the file formatters hand to a capture console to render."""
    from otto.logger import formatters

    rendered: list[str] = []
    for rich in (False, True):
        console = formatters._capture_console(rich)
        stock = console.print

        def counting(*objects, _stock=stock, **kwargs):
            rendered.extend(str(obj) for obj in objects)
            return _stock(*objects, **kwargs)

        monkeypatch.setattr(console, "print", counting)
    # The memo outlives a test: start each count from an empty one.
    formatters._markup_text.cache_clear()
    formatters._prefix_text.cache_clear()
    return rendered


def test_the_two_log_files_render_one_records_markup_once(tmp_path, monkeypatch):
    """``console.log`` and ``verbose.log`` show one record: its markup is rendered for both at once.

    Every line a host prints is such a record, so a second render is paid per
    line of output.
    """
    rendered = _count_markup_renders(monkeypatch)

    def emit() -> None:
        log = logging.getLogger("otto")
        # A backslash in a relayed line is Rich's to read; see the relayed-line tests below.
        log_relayed(log, logging.INFO, "[yellow]@h > | ", "first [x] \\ line")
        log.info("[yellow]@h > | second line", extra={"markup": True})
        log_relayed(log, logging.INFO, "[yellow]@h > | ", "first [x] \\ line")

    sinks = _log_and_read(tmp_path, monkeypatch, emit)
    assert rendered == [
        "[yellow]@h > | first \\[x] \\ line",
        "[yellow]@h > | second line",
        "[yellow]@h > | first \\[x] \\ line",
    ]
    for name in ("console.log", "verbose.log"):
        lines = [line.split("] ", 1)[1] for line in sinks[name].splitlines()]
        assert lines == [
            "@h > | first [x] \\ line",
            "@h > | second line",
            "@h > | first [x] \\ line",
        ]


@pytest.mark.parametrize("rich", [False, True])
def test_a_markup_render_is_not_reused_across_modes_or_emoji(rich):
    """A plain file and a rich one, or an emoji pass on and off, each get their own render."""
    from otto.logger import formatters

    formatters._markup_text.cache_clear()
    formatter, other = RichFormatter(), RichFormatter()
    formatter.rich, other.rich = rich, not rich

    def record(*, emoji: bool) -> logging.LogRecord:
        made = logging.LogRecord(
            "otto", logging.INFO, __file__, 1, "[bold]ok[/bold] :tada:", None, None
        )
        made.markup, made.emoji = True, emoji
        return made

    with_emoji = formatter.format(record(emoji=True)).split("] ", 1)[1]
    without = formatter.format(record(emoji=False)).split("] ", 1)[1]
    assert _ANSI.sub("", with_emoji) == "ok 🎉"
    assert _ANSI.sub("", without) == "ok :tada:"
    assert ("\x1b[" in with_emoji) is rich
    assert ("\x1b[" in other.format(record(emoji=True))) is (not rich)


def test_a_relayed_line_reaches_the_plain_log_files_without_a_render(tmp_path, monkeypatch):
    """A host's line in a plain log file is its prefix and the line: only the prefix is markup.

    Every line a host prints is such a record, and rendering each through a
    capture console was most of what the two files cost per line.
    """
    rendered = _count_markup_renders(monkeypatch)
    lines = ["first [x] line", "", "[    0.1] usb 1-1: new [/device] :warning: 日本語 🎉", "last"]

    def emit() -> None:
        log = logging.getLogger("otto")
        for line in lines:
            log_relayed(log, logging.INFO, "[yellow]@h > | ", line)
        log_relayed(log, logging.INFO, "[bold]@other   | ", "a [command]")

    sinks = _log_and_read(tmp_path, monkeypatch, emit)
    # Each prefix once, and once more before a probe line that checks the shortcut holds for it.
    probe = escape_relayed(formatters._RELAYED_PROBE)
    assert rendered == [
        "[yellow]@h > | ",
        f"[yellow]@h > | {probe}",
        "[bold]@other   | ",
        f"[bold]@other   | {probe}",
    ]
    for name in ("console.log", "verbose.log"):
        shown = [line.split("] ", 1)[1] for line in sinks[name].splitlines()]
        assert shown == [*(f"@h > | {line}" for line in lines), "@other   | a [command]"]


def test_a_relayed_line_in_a_rich_log_file_is_still_rendered(monkeypatch):
    """A rich log file carries the prefix's style as escape codes around the line: Rich's work."""
    rendered = _count_markup_renders(monkeypatch)
    formatter = RichFormatter()
    formatter.rich = True
    record = logging.LogRecord("otto", logging.INFO, __file__, 1, "[yellow]@h > | a", None, None)
    record.markup, record.emoji, record.relayed = True, False, "a"
    assert "\x1b[33m@h > | a\x1b[0m" in formatter.format(record)
    assert rendered == ["[yellow]@h > | a"]


# What a relayed line may hold that Rich reads, deletes, expands or measures.
_PIECES = [
    *"[]\\/=#@:.,-(){}%'\" 10",
    "red",
    "bold",
    "link=http://x",
    "smile",
    "\t",
    "\r",
    "\n",
    "\x00",
    "\x07",
    "\x08",
    "\x0b",
    "\x0c",
    "\x1b",
    "\x1b[31m",
    "\x7f",
    "\x85",
    "\xa0",
    "\xad",
    "é",
    "e\u0301",
    "日",
    "🎉",
    "\u200d",
    "\ufe0f",
    "\ufffd",
    "\udcff",
]

# Otto's own (a host's output, a host's command, a session's), and ones no prefix of otto's is:
# a tag left open, a trailing backslash, an escaped bracket, none.
_PREFIXES = [
    "[yellow]@localhost > | ",
    "[bold]@h   | ",
    "[yellow]@a/b > | ",
    "[yellow]@h\\[1] > | ",
    "[bold]",
    "",
    "open [",
    "[yellow",
    "ends in a backslash \\",
    "[yellow]tab\there > | ",
]


@pytest.mark.parametrize("seed", range(4))
def test_a_relayed_line_is_the_text_rich_renders_it_to(seed):
    """Whatever the line and the prefix, the file gets what the capture console would print."""
    import random

    from rich.errors import MarkupError

    from otto.logger import formatters
    from otto.logger.relay import escape_relayed

    rng = random.Random(seed)  # noqa: S311 — a repeatable sample, not a secret
    direct = 0
    for _ in range(1500):
        line = "".join(rng.choice(_PIECES) for _ in range(rng.randint(0, 10)))
        prefix = rng.choice(_PREFIXES)
        message = prefix + escape_relayed(line)
        try:
            rendered = formatters._render_markup(message, False, False)
        except MarkupError:
            # A prefix that is not otto's can make a tag Rich refuses; so it is refused still.
            with pytest.raises(MarkupError):
                formatters._markup_text(message, False, False, line)
            continue
        assert formatters._markup_text(message, False, False, line) == rendered, (prefix, line)
        direct += formatters._relayed_text(message, line) is not None
        # A record whose ``relayed`` is not the text its message ends with is rendered.
        assert formatters._markup_text(message, False, False, line + "x") == rendered
    # The comparison above is of the direct path, not of the render with itself.
    assert direct > 300


def test_a_rich_that_escapes_otherwise_leaves_a_relayed_line_to_the_capture_console(monkeypatch):
    """The shortcut is the capture console's text because a probe says so, not Rich's version.

    A Rich whose ``escape`` no longer makes a bracket print as written would
    render a relayed line otherwise than its prefix followed by the line.
    """
    import rich.markup

    from otto.logger import formatters
    from otto.logger.relay import escape_relayed

    formatters._markup_text.cache_clear()
    formatters._prefix_text.cache_clear()
    monkeypatch.setattr(rich.markup, "escape", lambda text: text)
    line = "[red]dev[/red] ok"
    message = "[yellow]@h > | " + escape_relayed(line)
    rendered = formatters._render_markup(message, False, False)
    assert rendered == "@h > | dev ok\n"
    assert formatters._markup_text(message, False, False, line) == rendered
    formatters._prefix_text.cache_clear()
